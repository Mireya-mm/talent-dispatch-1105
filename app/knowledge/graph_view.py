# SPDX-License-Identifier: MIT
"""知识图谱角色视图：把只读知识库转换成节点 + 边的图结构，并按角色切子集。

红线（对应 f30/f31/f42/只读核对）：
1. 数据一律来自 connect_ro() 只读知识库，代码里不写死、不新造节点（合成样本除外，已标注）。
2. 角色只决定「看哪些节点、高亮哪类」，不改变事实本身——同一份图谱，不同窗口。
3. 每条节点挂 source 来源位置（f42）；关联边只来自 edges 表，缺关联就是缺，不猜不拼。
4. 客户现场只拿 position/skill/document 中的规则基准单，不暴露口头变更证据草稿。
"""  # 模块说明

from app.knowledge.db import connect_ro  # 运行时唯一只读连接
from app.core.config import get  # 读角色视图配置与数据声明


# 节点类型中文名，供前端展示
TYPE_CN = {  # 类型 -> 中文
    "position": "岗位",  # 岗位事实
    "skill": "技能",  # 技能条件
    "link": "关联编号",  # 关联编号
    "document": "单据",  # 关联单据
    "evidence": "证据",  # 检索证据文档
}  # 结束


def _all_nodes(role):
    """从只读库构建全量节点（未过滤），每个节点带 id/type/label/source/detail。

    入参：role(str) 当前角色，用于客户现场剔除草稿型证据节点。
    出参：list[dict] 全量节点，字段 id/type/label/source/detail。
    失败行为：知识库为空返回空列表；不做补全、不造近似节点。
    """
    nodes = []  # 节点累积
    conn = connect_ro()  # 只读连接
    try:  # 一次扫描三张表
        facts = conn.execute("SELECT * FROM facts").fetchall()  # 事实表（岗位）
        edges = conn.execute("SELECT * FROM edges").fetchall()  # 关系表
        docs = conn.execute("SELECT * FROM documents").fetchall()  # 文档表（证据）
    finally:  # 无论成功失败
        conn.close()  # 关闭只读连接

    # 岗位节点：facts 表里 type=岗位
    for f in facts:  # 逐条事实
        if f["type"] != "岗位":  # 只看岗位类事实
            continue  # 跳过非岗位
        nodes.append({  # 岗位节点
            "id": f["id"],  # 岗位编号
            "type": "position",  # 类型
            "label": f["name"] or f["id"],  # 展示名
            "source": f["source"],  # 来源位置（f42）
            "detail": f["attrs_json"],  # 属性 JSON 串（硬条件/版本/关联编号），前端按需展示
        })  # 加入

    # 技能节点：edges 表里 rel=要求技能 的 to_id 去重
    seen_skill = set()  # 技能去重
    for e in edges:  # 逐条边
        if e["rel"] != "要求技能":  # 只看技能关系
            continue  # 跳过
        sid = e["to_id"]  # 技能节点编号
        if sid in seen_skill:  # 已存在
            continue  # 跳过重复
        seen_skill.add(sid)  # 记账
        nodes.append({  # 技能节点
            "id": sid,  # 技能名即编号
            "type": "skill",  # 类型
            "label": sid,  # 展示名
            "source": e["source"],  # 来源位置
            "detail": "技能条件",  # 说明
        })  # 加入

    # 关联编号节点：edges 表里 rel=关联单据 的 from_id 去重
    seen_link = set()  # 关联编号去重
    for e in edges:  # 逐条边
        if e["rel"] != "关联单据":  # 只看关联关系
            continue  # 跳过
        lid = e["from_id"]  # 关联编号
        if lid in seen_link:  # 已存在
            continue  # 跳过重复
        seen_link.add(lid)  # 记账
        nodes.append({  # 关联编号节点
            "id": lid,  # 关联编号
            "type": "link",  # 类型
            "label": lid,  # 展示名
            "source": e["source"],  # 来源位置
            "detail": "关联编号（图谱精确解析）",  # 说明
        })  # 加入

    # 单据节点：edges 表里 rel=关联单据 的 to_id 去重
    seen_doc = set()  # 单据去重
    for e in edges:  # 逐条边
        if e["rel"] != "关联单据":  # 只看关联关系
            continue  # 跳过
        did = e["to_id"]  # 单据编号
        if did in seen_doc:  # 已存在
            continue  # 跳过重复
        seen_doc.add(did)  # 记账
        nodes.append({  # 单据节点
            "id": did,  # 单据编号
            "type": "document",  # 类型
            "label": did,  # 展示名
            "source": e["source"],  # 来源位置
            "detail": "关联单据",  # 说明
        })  # 加入

    # 证据节点：documents 表；客户现场不拿草稿型证据（含未确认/口头变更字样的）
    for d in docs:  # 逐条文档
        text = (d["title"] or "") + " " + (d["content"] or "")  # 合成文本
        draftish = ("未确认" in text) or ("口头" in text) or ("电话" in text) or ("群消息" in text)  # 草稿型判定
        if role == "client_site" and draftish:  # 客户现场且是草稿型
            continue  # 不暴露草稿证据
        nodes.append({  # 证据节点
            "id": d["id"],  # 文档编号
            "type": "evidence",  # 类型
            "label": d["title"] or d["id"],  # 展示名
            "source": d["source"],  # 来源位置（f42）
            "detail": (d["content"] or "")[:120],  # 摘要
            "draft": draftish,  # 是否未确认草稿，供质量复核高亮
        })  # 加入

    return nodes  # 返回全量节点


def _all_edges():
    """从只读库读取全部关系边（from_id/rel/to_id/source）。

    入参：无。
    出参：list[dict] 关系边。
    失败行为：库为空返回空列表，不做推断补齐。
    """
    conn = connect_ro()  # 只读连接
    try:  # 读边
        rows = conn.execute("SELECT * FROM edges").fetchall()  # 全部边
    finally:  # 无论成功失败
        conn.close()  # 关闭连接
    return [  # 转成字典
        {"from": r["from_id"], "rel": r["rel"], "to": r["to_id"], "source": r["source"]}  # 单边
        for r in rows  # 遍历
    ]  # 返回


def build_role_graph(role):
    """按角色构建图谱视图：全量节点 -> 按 include 过滤 -> 按 highlight 标记重点。

    入参：role(str) 当前用户角色。
    出参：dict，{title,note,label,notice,highlight,nodes,edges,stats}。
    失败行为：角色无配置时降级为只读最小视图（仅 position），不抛异常、不放开数据。
    """
    view = get("graph_views", role) or {}  # 读该角色视图配置
    include = set(view.get("include") or ["position"])  # 可见节点类型，默认只岗位
    highlight = view.get("highlight") or ""  # 重点节点类型
    document_allow = set(view.get("document_allow") or [])  # 单据白名单前缀（客户现场用）

    nodes = _all_nodes(role)  # 全量节点
    edges = _all_edges()  # 全量边

    def visible(n):  # 节点可见性判定
        if n["type"] not in include:  # 类型不在白名单
            return False  # 不可见
        # 客户现场单据白名单：只保留指定前缀的单据（如 RULE）
        if n["type"] == "document" and document_allow:  # 有单据前缀限制
            return any(n["id"].startswith(p) for p in document_allow)  # 命中前缀才可见
        return True  # 其余按类型放行

    nodes = [n for n in nodes if visible(n)]  # 过滤节点
    ids = {n["id"] for n in nodes}  # 可见节点编号集合

    # 证据 -> 单据/岗位 的指向边：只按 evidence 的 source 文本里明示的已知编号精确匹配，
    # 不做模糊拼接（对应 f30）。命中才连，未命中保持孤立，绝不猜关联。
    known = [n for n in nodes if n["type"] in ("document", "position")]  # 可作为端点的已知实体
    for n in nodes:  # 逐节点
        if n["type"] != "evidence":  # 只处理证据
            continue  # 跳过非证据
        text = n["source"]  # 只看来源位置字段（明示事实），不看正文猜测
        for target in known:  # 逐已知实体
            # 精确匹配：编号作为完整词出现（前后非字母数字连字符），避免 POS-A 误配 POS-A1
            import re  # 局部导入正则
            if re.search(r"(?<![A-Za-z0-9-])" + re.escape(target["id"]) + r"(?![A-Za-z0-9-])", text):  # 命中
                edges.append({  # 补一条证据指向边
                    "from": n["id"],  # 证据节点
                    "rel": "证据指向",  # 关系
                    "to": target["id"],  # 被指向的单据/岗位
                    "source": n["source"],  # 来源位置
                })  # 加入

    # 边只保留两端都可见的，避免画到被隐藏的节点上
    edges = [e for e in edges if e["from"] in ids and e["to"] in ids]  # 过滤边

    for n in nodes:  # 逐节点标记重点
        n["highlight"] = (n["type"] == highlight)  # 类型命中即重点
        n["type_cn"] = TYPE_CN.get(n["type"], n["type"])  # 中文类型名

    return {  # 返回视图
        "role": role,  # 角色
        "label": view.get("label") or role,  # 角色中文名
        "title": view.get("title") or "知识图谱",  # 视图标题
        "note": view.get("note") or "",  # 视图说明
        "notice": get("knowledge", "seed_notice", "合成演练样本，不作基线"),  # 数据声明
        "highlight": highlight,  # 重点类型
        "nodes": nodes,  # 节点
        "edges": edges,  # 边
        "stats": {  # 统计
            "nodes": len(nodes),  # 节点数
            "edges": len(edges),  # 边数
            "unconfirmed": sum(1 for n in nodes if n.get("draft")),  # 未确认草稿数
        },  # 统计结束
    }  # 返回结束

# SPDX-License-Identifier: MIT
"""人工工单存储：核对产生的待办独立入库，与鉴权库/知识库分离。

红线说明：本库只记录「核对系统自己的工作流状态」（待处理/已确认/退回/叫停/恢复），
不写回需求单或交接单，不向真实人员发送安排。确认/叫停只能由持 token 的真人触发，
模型零审批权——代码里不存在模型调用本模块写状态的路径。

状态机：
    pending  待人工      核对产出的初始状态
    confirmed 已确认      业务负责人确认版本（confirm_version）
    rejected  退回补证    业务负责人退回（confirm_version）
    halted    已叫停      质量复核/管理员叫停（halt）
    resumed   已恢复      质量复核解除叫停（halt）
"""  # 模块说明

import sqlite3  # 标准库 SQLite
import json  # JSON 序列化（原因/证据列表入列）
from datetime import datetime  # 时间格式化
from pathlib import Path  # 路径处理
from app.core.config import ROOT, get  # 读配置与仓库根
from app.auth.auth_store import audit  # 审计留痕（统一写 auth 库审计表）

VALID_ACTIONS = ("confirm", "reject", "halt", "resume")  # 合法动作白名单
VALID_STATUS = ("pending", "confirmed", "rejected", "halted", "resumed")  # 合法状态白名单


def _path():
    """解析工单库路径。

    入参：无。
    出参：Path 绝对路径。
    失败行为：无（纯路径拼接）。
    """
    rel = get("workflow", "db_path", "data/workflow.db")  # 读配置路径
    p = Path(rel)  # 路径对象
    return p if p.is_absolute() else ROOT / p  # 相对拼仓库根


def _connect():
    """建立工单库连接（行按列名访问）。

    入参：无。
    出参：sqlite3.Connection。
    失败行为：文件不存在时建空库，由调用方决定是否需要初始化。
    """
    p = _path()  # 取路径
    p.parent.mkdir(parents=True, exist_ok=True)  # 建父目录
    conn = sqlite3.connect(str(p))  # 连接（不存在则建）
    conn.row_factory = sqlite3.Row  # 按列名访问
    return conn  # 返回连接


def _now():
    """当前时间字符串（工单与审计用）。

    入参：无。
    出参：str ISO 风格时间。
    失败行为：无。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")  # 格式化当前时间


def init_task_db():
    """初始化工单库（幂等建表 + 幂等补列）。

    入参：无。
    出参：dict，{"created": bool} 是否新建表。
    失败行为：异常直接抛出，服务启动失败——不放空表运行。
    """
    conn = _connect()  # 连接
    try:  # 建表
        cur = conn.cursor()  # 游标
        before = cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()  # 建前状态
        cur.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            position_code TEXT NOT NULL,
            actor TEXT NOT NULL,
            status TEXT NOT NULL,
            reasons TEXT NOT NULL,
            evidence_ids TEXT NOT NULL,
            version_result TEXT NOT NULL,
            scope_reason TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            decided_by TEXT NOT NULL DEFAULT '',
            decided_at TEXT NOT NULL DEFAULT '',
            decision_note TEXT NOT NULL DEFAULT '',
            actor_seen_at TEXT NOT NULL DEFAULT ''
        )""")  # 工单表（actor_seen_at：提交人查看决策结果的已读时间，闭环通知用）
        cols = [r["name"] for r in cur.execute("PRAGMA table_info(tasks)").fetchall()]  # 现有列
        if "actor_seen_at" not in cols:  # 旧库补列（幂等迁移）
            cur.execute("ALTER TABLE tasks ADD COLUMN actor_seen_at TEXT NOT NULL DEFAULT ''")  # 补列
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tasks_batch_pos ON tasks(batch_id,position_code)")  # 自然键索引
        conn.commit()  # 提交
        return {"created": before is None}  # 返回结果
    finally:  # 无论成功失败
        conn.close()  # 关闭


def upsert_task(batch_id, position_code, actor, reasons, evidence_ids, version_result, scope_reason):
    """核对产出转人工时落工单；同批次+岗位已存在则刷新并复位为待处理。

    入参：batch_id(str) 批次；position_code(str) 岗位；actor(str) 提交人；
         reasons(list[str]) 转人工原因；evidence_ids(list[str]) 证据编号；
         version_result(dict) 版本规则结论；scope_reason(str) 范围核对说明。
    出参：dict，{"id":int,"status":str,"created":bool}。
    失败行为：JSON 序列化异常由全局兜底；不写回任何业务单据，只动本库工单表。
    """
    now = _now()  # 当前时间
    reasons_s = json.dumps(reasons or [], ensure_ascii=False)  # 原因序列化
    evidence_s = json.dumps(evidence_ids or [], ensure_ascii=False)  # 证据序列化
    version_s = json.dumps(version_result or {}, ensure_ascii=False)  # 版本结论序列化
    conn = _connect()  # 连接
    try:  # 查重并写
        cur = conn.cursor()  # 游标
        row = cur.execute(  # 按自然键查已有工单
            "SELECT id FROM tasks WHERE batch_id=? AND position_code=?", (batch_id, position_code)
        ).fetchone()  # 已有记录
        if row:  # 已存在：刷新待办内容，状态复位 pending
            tid = row["id"]  # 取主键
            cur.execute(  # 更新并复位
                """UPDATE tasks SET actor=?,status='pending',reasons=?,evidence_ids=?,
                   version_result=?,scope_reason=?,updated_at=?,decided_by='',decided_at='',decision_note=''
                   WHERE id=?""",  # SQL
                (actor, reasons_s, evidence_s, version_s, scope_reason, now, tid),  # 参数
            )  # 更新结束
            created = False  # 非新建
        else:  # 不存在：新建工单
            cur = cur.execute(  # 插入
                """INSERT INTO tasks(batch_id,position_code,actor,status,reasons,evidence_ids,
                   version_result,scope_reason,created_at,updated_at)
                   VALUES(?,?,?,'pending',?,?,?,?,?,?)""",  # SQL
                (batch_id, position_code, actor, reasons_s, evidence_s, version_s, scope_reason, now, now),  # 参数
            )  # 插入结束
            tid = cur.lastrowid  # 新主键
            created = True  # 新建标记
        conn.commit()  # 提交
        return {"id": tid, "status": "pending", "created": created}  # 返回结果
    finally:  # 无论成功失败
        conn.close()  # 关闭


def _row_to_dict(r):
    """工单行转前端字典（反序列化 JSON 列）。

    入参：r(sqlite3.Row) 工单行。
    出参：dict，前端可读结构。
    失败行为：JSON 损坏时按空值降级，不让单条坏数据拖垮整页。
    """
    def loads(s, default):  # 局部安全反序列化
        try:  # 尝试解析
            return json.loads(s) if s else default  # 有值则解析
        except (ValueError, TypeError):  # 坏 JSON
            return default  # 降级默认值
    return {  # 转换
        "id": r["id"],  # 主键
        "batch_id": r["batch_id"],  # 批次
        "position_code": r["position_code"],  # 岗位
        "actor": r["actor"],  # 提交人
        "status": r["status"],  # 状态
        "reasons": loads(r["reasons"], []),  # 转人工原因
        "evidence_ids": loads(r["evidence_ids"], []),  # 证据编号
        "version_result": loads(r["version_result"], {}),  # 版本结论
        "scope_reason": r["scope_reason"],  # 范围说明
        "created_at": r["created_at"],  # 创建时间
        "updated_at": r["updated_at"],  # 更新时间
        "decided_by": r["decided_by"],  # 决策人
        "decided_at": r["decided_at"],  # 决策时间
        "decision_note": r["decision_note"],  # 决策备注
        "has_update": bool(r["decided_by"]) and not (r["actor_seen_at"] or ""),  # 决策后提交人未读（闭环通知）
        "actor_seen_at": r["actor_seen_at"] or "",  # 提交人已读时间
    }  # 返回


def list_tasks(role, username):
    """按角色视图列出工单（一线只看自己提交的，客户只看已确认结果用途）。

    入参：role(str) 角色；username(str) 当前用户名。
    出参：list[dict] 工单列表（按更新时间倒序）。
    失败行为：未知角色按最严格处理——只返回本人提交的工单，不多看。
    """
    conn = _connect()  # 连接
    try:  # 按角色过滤查询
        if role == "frontline":  # 一线：只看自己提交的变更进度
            rows = conn.execute(  # 按提交人
                "SELECT * FROM tasks WHERE actor=? ORDER BY updated_at DESC,id DESC", (username,)
            ).fetchall()  # 查询
        elif role == "client_site":  # 客户现场：只看已确认的结果用途，不碰待办
            rows = conn.execute(  # 只看已确认
                "SELECT * FROM tasks WHERE status='confirmed' ORDER BY updated_at DESC,id DESC"
            ).fetchall()  # 查询
        elif role in ("business_owner", "quality_review", "admin"):  # 业务/质量/管理员：看全部待办
            rows = conn.execute(  # 全部
                "SELECT * FROM tasks ORDER BY updated_at DESC,id DESC"
            ).fetchall()  # 查询
        else:  # 未知角色 fail-closed：只看本人，且通常无本人记录
            rows = conn.execute(  # 最严格
                "SELECT * FROM tasks WHERE actor=? ORDER BY updated_at DESC,id DESC", (username,)
            ).fetchall()  # 查询
        return [_row_to_dict(r) for r in rows]  # 转字典列表
    finally:  # 无论成功失败
        conn.close()  # 关闭


def mark_seen(actor):
    """提交人查看决策结果后标记已读（只清本人工单的未读标志）。

    入参：actor(str) 提交人用户名。
    出参：int 标记已读的工单数。
    失败行为：无记录返回 0，不抛异常。
    """
    conn = _connect()  # 连接
    try:  # 批量标记
        cur = conn.cursor()  # 游标
        cur.execute(  # 仅更新本人且有决策结果的工单
            "UPDATE tasks SET actor_seen_at=? WHERE actor=? AND decided_by<>'' AND actor_seen_at=''",
            (_now(), actor),  # 已读时间
        )  # 更新结束
        conn.commit()  # 提交
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0  # 返回条数
    finally:  # 无论成功失败
        conn.close()  # 关闭


def stats_summary():
    """风险日报统计：状态分布、近 7 日趋势、版本不一致数、超时待办、提交人排行。

    入参：无（全量工单，聚合后返回）。
    出参：dict，{"total", "by_status", "by_day", "version_inconsistent",
              "overdue", "overdue_list", "by_actor"}。
    失败行为：版本结论 JSON 损坏按缺失降级，不拖垮整份报告。
    """
    conn = _connect()  # 连接
    try:  # 聚合查询
        rows = conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC,id DESC").fetchall()  # 全量
        tasks = [_row_to_dict(r) for r in rows]  # 转字典
        by_status = {}  # 状态分布
        for t in tasks:  # 逐单累计
            by_status[t["status"]] = by_status.get(t["status"], 0) + 1  # 计数
        by_day = {}  # 近 7 日每日核对量（按 updated_at 日期）
        for t in tasks:  # 逐单累计
            day = (t["updated_at"] or "")[:10]  # 取日期部分
            if day:  # 有日期
                by_day[day] = by_day.get(day, 0) + 1  # 计数
        version_inconsistent = 0  # 版本不一致单数
        for t in tasks:  # 逐单判定
            vr = t.get("version_result") or {}  # 版本结论
            if vr.get("consistent") is False:  # 明确不一致
                version_inconsistent += 1  # 计数
        overdue_list = [  # 超时未确认（待处理超过 24 小时）
            t for t in tasks  # 遍历
            if t["status"] == "pending" and _hours_since(t["created_at"]) >= 24  # 超时判定
        ]  # 超时清单
        by_actor = {}  # 提交人排行（提交次数）
        for t in tasks:  # 逐单累计
            by_actor[t["actor"]] = by_actor.get(t["actor"], 0) + 1  # 计数
        return {  # 返回聚合
            "total": len(tasks),  # 总单数
            "by_status": by_status,  # 状态分布
            "by_day": dict(sorted(by_day.items())[-7:]),  # 近 7 日（按日期升序）
            "version_inconsistent": version_inconsistent,  # 版本不一致数
            "overdue": len(overdue_list),  # 超时数
            "overdue_list": overdue_list[:10],  # 超时明细（最多 10 条）
            "by_actor": dict(sorted(by_actor.items(), key=lambda kv: -kv[1])[:5]),  # 提交人 Top5
        }  # 聚合结束
    finally:  # 无论成功失败
        conn.close()  # 关闭


def _hours_since(ts):
    """计算距给定时间字符串的小时数（超时提醒用）。

    入参：ts(str) 「YYYY-MM-DD HH:MM:SS」格式时间。
    出参：float 小时数；解析失败返回 0（不误报超时）。
    失败行为：空值/坏格式返回 0。
    """
    if not ts:  # 空时间
        return 0.0  # 不计超时
    try:  # 解析
        from datetime import datetime as dt  # 局部导入
        delta = dt.now() - dt.strptime(ts[:19], "%Y-%m-%d %H:%M:%S")  # 时间差
        return delta.total_seconds() / 3600.0  # 转小时
    except (ValueError, TypeError):  # 坏格式
        return 0.0  # 不误报


def get_task(task_id):
    """按主键取单条工单。

    入参：task_id(int) 工单主键。
    出参：dict|None，不存在返回 None。
    失败行为：无（纯查询）。
    """
    conn = _connect()  # 连接
    try:  # 查询
        r = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()  # 单行
        return _row_to_dict(r) if r else None  # 转换或空
    finally:  # 无论成功失败
        conn.close()  # 关闭


def transition(task_id, action, actor, note=""):
    """状态流转：confirm/reject/halt/resume，全部写审计，只动本库工单表。

    入参：task_id(int) 工单主键；action(str) 合法动作；actor(str) 决策人持 token；
         note(str) 决策备注。
    出参：dict，{"ok":bool,"reason":str,"task":dict|None}。
    失败行为：工单不存在/动作非法/状态不允许一律 ok=False，不改库；
             权限不在此校验（由路由 require 强制），此处只做状态机合法性。
    """
    if action not in VALID_ACTIONS:  # 动作白名单
        return {"ok": False, "reason": "未知动作", "task": None}  # 拒绝
    target = {  # 动作 -> 目标状态与前置约束
        "confirm": "confirmed",  # 确认版本
        "reject": "rejected",  # 退回补证
        "halt": "halted",  # 叫停
        "resume": "resumed",  # 恢复
    }[action]  # 目标状态
    conn = _connect()  # 连接
    try:  # 流转
        cur = conn.cursor()  # 游标
        row = cur.execute("SELECT id,status FROM tasks WHERE id=?", (task_id,)).fetchone()  # 查当前
        if row is None:  # 工单不存在
            return {"ok": False, "reason": "工单不存在", "task": None}  # 拒绝
        # 人工确认注释：叫停是对整批的保护动作，任何状态都允许叫停；
        # 恢复只从 halted 出发；确认/退回不覆盖已叫停的工单，避免叫停被静默解除。
        if action == "resume" and row["status"] != "halted":  # 恢复前置校验
            return {"ok": False, "reason": "仅已叫停的工单可恢复", "task": None}  # 拒绝
        if action in ("confirm", "reject") and row["status"] == "halted":  # 叫停期间禁确认
            return {"ok": False, "reason": "工单已叫停，需先恢复再处理", "task": None}  # 拒绝
        now = _now()  # 当前时间
        cur.execute(  # 更新状态与决策留痕
            "UPDATE tasks SET status=?,updated_at=?,decided_by=?,decided_at=?,decision_note=? WHERE id=?",  # SQL
            (target, now, actor, now, (note or "")[:200], task_id),  # 参数（备注截断防超长）
        )  # 更新结束
        conn.commit()  # 提交
        audit(actor, "task_" + action, f"工单#{task_id} {row['status']}→{target}")  # 审计留痕
        updated = cur.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()  # 取最新
        return {"ok": True, "reason": "ok", "task": _row_to_dict(updated)}  # 返回
    finally:  # 无论成功失败
        conn.close()  # 关闭

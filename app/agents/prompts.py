# SPDX-License-Identifier: MIT
"""提示词加载：三能力共用一份系统约束，来自 docs/提示词.md 设计稿。

框架接入（LangChain-core）：用户提示词用 langchain_core.prompts.ChatPromptTemplate
渲染，属于课程六框架之一 "LangChain" 的真实调用；框架不可用或渲染异常时降级到
标准库 str.format，保证 prompt 内容与旧版逐字一致，不破坏既有链路。
"""
# 模块说明

from app.core.config import get  # 读取配置（提示词版本）

SYSTEM_CONSTRAINT = """你是「派遣岗位需求与到岗交接」业务核对助手，只处理本批次脱敏只读资料。
硬性约束：
1. 只读，不得写回任何单据、不得发送外部消息、不得调用执行接口。
2. 只输出草稿，正式确认由业务负责人完成，你没有审批权。
3. 不得编造：没有的字段标「缺失」，读不出来标「未识别」，没人确认标「未确认」，三类分开。
4. 每条结论附「来源位置」和「确认状态」，给不出就不输出。
5. 不得覆盖原值、不得省掉人工确认、不得把未确认项算到接收方。
6. 不得自动决定录用或派遣资格、不得向真实人员发安排。
7. 不得把「80单/22%」等演练样本当真实基线。
8. 时间只用业务发生时间与系统接收时间，回填时间不是发生时间。
9. 拿不准输出「转人工」并说明原因，禁止静默降级为通过。
10. 只给一页缺项清单和来源位置，不写长摘要。
输出必须是 JSON，字段：batch_id, scope, changes, missing_items, handover_draft,
human_review。changes 每项含 field/old_value/new_value/source_ref/
occurred_at/received_at/status。不要输出 version_check——版本结论由确定性规则给，
不由你判断。不得输出 JSON 之外的文字。"""  # 系统约束，版本结论明确排除，红线自洽

# 用户提示词模板：只用简单占位符，兼容 ChatPromptTemplate 与 str.format 两种渲染器。
# 模板文本与旧版逐字一致，保证模型输入不变。
_USER_TEMPLATE = """提示词版本：{prompt_version}
批次：{batch_id}
岗位代号：{position_code}
关联编号：{link}
—— 脱敏需求单 ——
{demand_doc}
—— 脱敏交接单 ——
{handover_doc}
—— 电话/群消息转写 ——
{oral_text}{evidence_block}
请只抽取「技能条件、班次、地点、岗位代号、截止时间」五类口头变更，
每条给出来源位置；比对三份版本，列缺项与未确认项；产出交接草稿。
版本结论由确定性规则复核，你只给草稿。"""


def _render(template, values):
    """用 LangChain ChatPromptTemplate 渲染模板，失败降级 str.format。

    入参：template(str) 含 {变量} 的模板；values(dict) 变量字典。
    出参：str 渲染后的提示词。
    失败行为：框架缺失/渲染异常一律降级标准库 str.format，内容与旧版一致。
    """
    try:  # 优先走 LangChain-core（课程框架真实调用）
        from langchain_core.prompts import ChatPromptTemplate  # 框架导入
        prompt = ChatPromptTemplate.from_messages([("user", template)])  # 构造模板
        return prompt.format_messages(**values)[0].content  # 渲染并取文本
    except Exception:  # 框架不可用/渲染异常
        return template.format(**values)  # 降级：标准库渲染


def user_prompt(batch_id, position_code, demand_doc, handover_doc, oral_text, link_key, evidence=None):
    """构造用户提示词：把脱敏单据、口头变更原文与知识库检索证据交给模型抽取。

    入参：batch_id(str) 批次；position_code(str) 岗位代号；demand_doc(str) 需求单文本；
          handover_doc(str) 交接单文本；oral_text(str) 电话/群消息转写；link_key(str) 关联编号；
          evidence(list[dict]|None) 知识库检索到的证据片段（RAG 检索部分），可为 None。
    出参：str 用户提示词。
    失败行为：无（纯字符串拼接）；evidence 为空时不注入证据段，不改变原有行为。
    """
    p = get("harness", "prompt_version", "v0.1")  # 读提示词版本，便于追溯
    # RAG 增强注释：证据来自只读知识库检索，带来源位置；只作参考上下文，
    # 版本一致性仍由确定性规则判、模型不给版本结论——检索结果不能越过红线。
    evidence_block = ""  # 证据段默认为空
    if evidence:  # 有检索证据
        lines = [  # 逐条拼证据
            f"- {e['title']}｜来源：{e['source']}｜{e['snippet']}" for e in evidence  # 证据行
        ]  # 证据行结束
        evidence_block = "\n—— 知识库检索证据（仅供参考，带来源位置）——\n" + "\n".join(lines) + "\n"  # 证据段
    values = {  # 模板变量（先把带表达式的值算好，模板里只留简单占位符）
        "prompt_version": p,  # 提示词版本
        "batch_id": batch_id,  # 批次
        "position_code": position_code,  # 岗位代号
        "link": link_key or "缺失（不得拼接，转人工）",  # 关联编号
        "demand_doc": demand_doc,  # 需求单
        "handover_doc": handover_doc,  # 交接单
        "oral_text": oral_text,  # 口头变更原文
        "evidence_block": evidence_block,  # 证据段
    }
    return _render(_USER_TEMPLATE, values)  # 渲染（LangChain 优先，标准库兜底）

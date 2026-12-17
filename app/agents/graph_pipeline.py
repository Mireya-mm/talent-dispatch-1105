# SPDX-License-Identifier: MIT
"""LangGraph 编排层（课程六框架之一 "LangGraph" 的真实接入）。

用 StateGraph 把 Harness 三能力编排成有向图：scope → check → handover。
节点函数复用 app.agents.harness 的三个纯函数，红线不变：
  - 版本结论仍由确定性规则给，模型只出草稿；
  - 人工闸门仍由 evaluate_human_review 判，未确认一律转人工；
  - 图只负责编排顺序与状态流转，不给模型任何审批权。

框架不可用时由 harness.run_pipeline 的 try/except 回落到原顺序调用，
保证功能零回退；本模块 import 失败不影响既有链路。
"""

from langgraph.graph import StateGraph, END  # LangGraph 图编排核心
from typing import TypedDict  # 状态类型

from app.agents.harness import (  # 复用现有三能力（纯函数，不改逻辑）
    capability_scope,  # 能力1 范围核对
    capability_check,  # 能力2 资料版本核对
    capability_handover,  # 能力3 交接草稿整理
)


class ReviewState(TypedDict, total=False):
    """图状态：贯穿三节点的上下文。total=False 允许分批写入，不要求一次给全。"""
    batch_id: str  # 批次
    position_code: str  # 岗位代号
    demand_doc: str  # 需求单
    handover_doc: str  # 交接单
    oral_text: str  # 口头变更
    link_key: str  # 关联编号
    scope: dict  # 能力1输出
    check: dict  # 能力2输出
    handover: dict  # 能力3输出


def _scope_node(state: ReviewState) -> dict:
    """节点1：场景范围核对。入参状态，出参只写 scope 字段。"""
    scope = capability_scope(state["batch_id"], state["position_code"])  # 复用能力1
    return {"scope": scope}  # 写入状态


def _check_node(state: ReviewState) -> dict:
    """节点2：资料与版本核对。入参状态，出参只写 check 字段。"""
    check = capability_check(  # 复用能力2
        state["batch_id"], state["position_code"],  # 批次/岗位
        state["demand_doc"], state["handover_doc"],  # 两份单据
        state["oral_text"], state["link_key"],  # 口头变更/关联编号
    )
    return {"check": check}  # 写入状态


def _handover_node(state: ReviewState) -> dict:
    """节点3：交接草稿整理。入参状态，出参只写 handover 字段。"""
    handover = capability_handover(state["check"], state["scope"])  # 复用能力3
    return {"handover": handover}  # 写入状态


def build_graph():
    """构造并编译三节点顺序图：START → scope → check → handover → END。

    出参：已编译的 CompiledGraph。
    说明：图为线性三节点，等价于原顺序调用；用图表达是为了让编排可视化、
    可扩展（后续加分支节点无需改 harness），不改变任何业务结论。
    """
    builder = StateGraph(ReviewState)  # 以状态类型建图
    builder.add_node("scope", _scope_node)  # 节点1
    builder.add_node("check", _check_node)  # 节点2
    builder.add_node("handover", _handover_node)  # 节点3
    builder.set_entry_point("scope")  # 入口
    builder.add_edge("scope", "check")  # 边：范围 → 核对
    builder.add_edge("check", "handover")  # 边：核对 → 交接
    builder.add_edge("handover", END)  # 出口
    return builder.compile()  # 编译返回


# 模块级单例：进程内只编译一次，避免每次请求重复构图。
GRAPH = build_graph()


def run_pipeline_via_graph(batch_id, position_code, demand_doc, handover_doc, oral_text, link_key):
    """以 LangGraph 图跑一次完整核对，返回与 harness.run_pipeline 同构的结果。

    入参/出参：同 harness.run_pipeline（保持上层零改动）。
    失败行为：由调用方 harness.run_pipeline 的 try/except 回落原实现。
    """
    final = GRAPH.invoke({  # 执行图
        "batch_id": batch_id,  # 批次
        "position_code": position_code,  # 岗位
        "demand_doc": demand_doc,  # 需求单
        "handover_doc": handover_doc,  # 交接单
        "oral_text": oral_text,  # 口头变更
        "link_key": link_key,  # 关联编号
    })  # 执行结束
    scope = final["scope"]  # 取能力1结果
    check = final["check"]  # 取能力2结果
    handover = final["handover"]  # 取能力3结果
    return {  # 组装为与原 run_pipeline 完全一致的字段
        "batch_id": batch_id,  # 批次
        "scope": {"in_scope": scope["in_scope"], "reason": scope["reason"]},  # 范围结论
        "version_check": check["version_result"],  # 版本结论（规则来源）
        "link_check": check["link_result"],  # 关联结论（规则来源）
        "check": check,  # 核对细节
        "draft": handover["draft"],  # 草稿
        "human_review": handover["human_review"],  # 人工判定
        "evidence_ids": ["f10", "f11", "f13", "f30", "f42", "f50"],  # 证据编号
    }

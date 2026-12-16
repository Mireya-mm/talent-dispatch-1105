# SPDX-License-Identifier: MIT
"""人工工作流路由：待办列表、确认版本、退回补证、叫停、恢复。

所有动作都必须持 token 且由权限矩阵放行（require），模型无任何 token 进不来。
确认/退回接上 app/human/gate.py 的 confirm_result()（原有闸门入口），
模型零审批权——代码里不存在模型调用这些路由的路径。
"""  # 模块说明

from fastapi import APIRouter, Depends  # 路由器与依赖注入
from pydantic import BaseModel  # 请求体模型
from app.core.response import ok, fail  # 统一响应
from app.auth.deps import require  # 权限依赖
from app.human.gate import confirm_result  # 原有人工确认闸门
from app.workflow import task_store  # 工单存储


class DecisionRequest(BaseModel):  # 决策请求体（确认/退回/叫停/恢复通用）
    note: str = ""  # 决策备注（人工填写，留痕用）


router = APIRouter(prefix="/v1", tags=["workflow"])  # 路由前缀


@router.get("/tasks")  # 待办列表（按角色视图）
def list_tasks(user: dict = Depends(require("read"))):
    """列出当前角色可见的待办工单。

    入参：user(dict) 当前用户（需 read 权限）。
    出参：统一结构，data 为角色过滤后的工单列表（含 has_update 未读标志）。
    失败行为：未知角色按最严格处理（只看本人提交的），不多看。
    """
    return ok(task_store.list_tasks(user["role"], user["username"]))  # 按角色返回


@router.post("/tasks/seen")  # 提交人标记已读（闭环通知）
def mark_tasks_seen(user: dict = Depends(require("read"))):
    """提交人查看决策结果后批量标记已读，清除「新回复」提示。

    入参：user(dict) 当前用户（一线看自己的工单，标记只影响本人）。
    出参：统一结构，data 为标记条数。
    失败行为：无记录返回 0，不报错。
    """
    n = task_store.mark_seen(user["username"])  # 批量标记
    return ok({"marked": n})  # 返回条数


@router.get("/reports/risk")  # 风险日报（聚合统计，只读）
def risk_report(user: dict = Depends(require("read"))):
    """风险日报：工单状态分布、近 7 日趋势、版本不一致数、超时未确认清单。

    入参：user(dict) 当前用户（需 read 权限；前端只对管理角色展示入口）。
    出参：统一结构，data 为聚合统计。
    失败行为：统计只读聚合，坏数据按缺失降级，不影响整体返回。
    """
    return ok(task_store.stats_summary())  # 返回聚合


def _decide(task_id, action, note, user, perm_action):
    """确认类动作的公共处理：闸门二次校验 + 状态流转 + 统一响应。

    入参：task_id(int) 工单主键；action(str) confirm/reject/halt/resume；
         note(str) 备注；user(dict) 当前用户；perm_action(str) 依赖已校验的权限名。
    出参：统一结构；闸门拒绝/状态非法返回 fail，成功返回流转后工单。
    失败行为：闸门二次校验不通过一律拒绝，绝不静默放行。
    """
    # 人工确认注释：confirm/reject 走原有 confirm_result() 闸门做二次校验（业务负责人确认版本），
    # halt/resume 是质量复核/管理员的质量保护动作，不走版本确认闸门，但仍由 require 强制权限。
    if action in ("confirm", "reject"):  # 版本确认类
        gate = confirm_result(user["role"], action, {"task_id": task_id})  # 闸门二次校验
        if not gate["allowed"]:  # 闸门拒绝
            return fail("FORBIDDEN", gate["reason"])  # 拒绝，不放行
    r = task_store.transition(task_id, action, user["username"], note)  # 状态流转（内部写审计）
    if not r["ok"]:  # 流转失败（工单不存在/状态非法）
        return fail("BAD_REQUEST", r["reason"])  # 拒绝
    return ok(r["task"])  # 返回流转后工单


@router.post("/tasks/{task_id}/confirm")  # 业务负责人确认版本
def confirm_task(task_id: int, req: DecisionRequest, user: dict = Depends(require("confirm_version"))):
    """业务负责人确认工单版本（红线：只有 business_owner 有 confirm_version 权限）。

    入参：task_id(int) 工单主键；req(DecisionRequest) 备注；user(dict) 当前用户。
    出参：统一结构，data 为确认后工单。
    失败行为：无 confirm_version 权限由依赖拒绝；闸门或状态非法返回 fail。
    """
    return _decide(task_id, "confirm", req.note, user, "confirm_version")  # 走公共处理


@router.post("/tasks/{task_id}/reject")  # 业务负责人退回补证
def reject_task(task_id: int, req: DecisionRequest, user: dict = Depends(require("confirm_version"))):
    """业务负责人退回工单补证据（确认权同一人，退回不改业务单据）。

    入参：task_id(int) 工单主键；req(DecisionRequest) 备注；user(dict) 当前用户。
    出参：统一结构，data 为退回后工单。
    失败行为：无权限由依赖拒绝；状态非法返回 fail。
    """
    return _decide(task_id, "reject", req.note, user, "confirm_version")  # 走公共处理


@router.post("/tasks/{task_id}/halt")  # 质量复核/管理员叫停
def halt_task(task_id: int, req: DecisionRequest, user: dict = Depends(require("halt"))):
    """质量复核或管理员叫停工单（红线：叫停权与确认权分离）。

    入参：task_id(int) 工单主键；req(DecisionRequest) 备注；user(dict) 当前用户。
    出参：统一结构，data 为叫停后工单。
    失败行为：无 halt 权限由依赖拒绝；工单不存在返回 fail。
    """
    return _decide(task_id, "halt", req.note, user, "halt")  # 走公共处理


@router.post("/tasks/{task_id}/resume")  # 质量复核/管理员恢复
def resume_task(task_id: int, req: DecisionRequest, user: dict = Depends(require("halt"))):
    """质量复核或管理员恢复被叫停的工单（仅 halted 状态可恢复）。

    入参：task_id(int) 工单主键；req(DecisionRequest) 备注；user(dict) 当前用户。
    出参：统一结构，data 为恢复后工单。
    失败行为：无 halt 权限由依赖拒绝；非 halted 状态返回 fail。
    """
    return _decide(task_id, "resume", req.note, user, "halt")  # 走公共处理

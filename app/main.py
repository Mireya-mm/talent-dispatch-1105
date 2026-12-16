# SPDX-License-Identifier: MIT
"""FastAPI 应用入口：全局异常兜底 + 挂载路由。"""  # 模块说明

from contextlib import asynccontextmanager  # 启动事件上下文管理
from fastapi import FastAPI, Request  # FastAPI 主类与请求对象
from fastapi.exceptions import RequestValidationError  # 参数校验异常
from fastapi.responses import HTMLResponse  # 首页 HTML 响应
from app.core.config import ROOT  # 仓库根，用于定位首页文件
from app.api.routes import router as api_router  # 导入路由
from app.api.auth_routes import router as auth_router  # 鉴权/管理路由
from app.api.workflow_routes import router as workflow_router  # 人工工作流路由（待办/确认/叫停）
from app.core.config import get  # 读取配置
from app.core.response import fail_response  # 统一失败响应
from app.auth.deps import AuthError  # 鉴权异常类型
from app.auth.auth_store import ensure_demo_accounts  # 账号库初始化（幂等，含五角色演示账号）
from app.workflow.task_store import init_task_db  # 工单库初始化（幂等）
from app.workflow.config_store import load_pilot_positions  # 试点清单持久化恢复
from app.core.config import set as set_config  # 运行期写入内存配置


@asynccontextmanager  # 生命周期上下文
async def lifespan(app: FastAPI):  # 应用生命周期
    """启动时确保鉴权库存在（幂等）。

    入参：app(FastAPI) 应用实例。
    出参：无（上下文生成器）。
    失败行为：初始化异常向上抛，服务启动失败——宁可起不来也不放空账号库。
    """
    # 安全审查注释：部署沙箱可能不带 data/auth.db（被忽略规则排除），
    # 启动时幂等建库并创建引导管理员 + 五角色演示账号，保证线上一定能登录、能体验各角色；
    # 已存在的账号不动，不覆盖用户注册的数据。
    ensure_demo_accounts()  # 幂等初始化：建表 + 引导管理员 + 演示账号
    init_task_db()  # 幂等初始化人工工单库（待办/确认/叫停的工作流状态）
    # 试点清单持久化：锁定过的清单从库中恢复进内存配置，
    # 服务重启后不再退回「未锁定（整批暂停）」，业务主流程不因重启断链。
    saved = load_pilot_positions()  # 读持久化清单
    if saved:  # 有历史锁定
        set_config("pilot", "position_list", saved)  # 恢复进内存（config.yaml 仍是初始值）
    yield  # 交还控制权给应用运行期


app = FastAPI(  # 创建应用实例
    title=get("app", "name"),  # 标题读配置
    version=get("app", "version"),  # 版本读配置
    lifespan=lifespan,  # 启动时幂等初始化账号库
)  # 应用实例

app.include_router(api_router)  # 挂载接口路由
app.include_router(auth_router)  # 挂载鉴权/管理路由
app.include_router(workflow_router)  # 挂载人工工作流路由


@app.get("/", response_class=HTMLResponse, include_in_schema=False)  # 首页：交互演示
def index():
    """返回自包含的交互演示首页（打开网址即可看完整核对流程）。

    入参：无。
    出参：HTMLResponse，index.html 内容。
    失败行为：文件缺失时返回简易提示页，不让根路径 500。
    """
    p = ROOT / "index.html"  # 首页文件路径
    if p.exists():  # 文件存在
        return HTMLResponse(p.read_text(encoding="utf-8"))  # 返回页面
    return HTMLResponse("<h2>演示页缺失，请访问 /docs 查看接口</h2>")  # 兜底提示


@app.exception_handler(AuthError)  # 鉴权异常处理器
async def auth_error_handler(request, exc):
    """鉴权失败时返回统一结构，HTTP 403，不裸露内部细节。

    入参：request(Request) 请求对象；exc(AuthError) 鉴权异常。
    出参：JSONResponse，统一失败结构，HTTP 403。
    失败行为：无（纯转换）。
    """
    return fail_response("FORBIDDEN", exc.msg, 403)  # 统一失败响应


@app.exception_handler(RequestValidationError)  # 参数校验异常处理器
async def validation_handler(request, exc):
    """参数校验失败时返回统一结构，不裸露 FastAPI 默认错误体。

    入参：request(Request) 请求对象；exc(RequestValidationError) 校验异常。
    出参：JSONResponse，统一失败结构，HTTP 422。
    失败行为：无（纯转换）。
    """
    return fail_response("BAD_REQUEST", "请求参数不合法", 422)  # 统一失败响应


@app.exception_handler(Exception)  # 全局异常兜底
async def global_exception_handler(request, exc):
    """任何未捕获异常都包成统一结构，绝不裸露 500 堆栈。

    入参：request(Request) 请求对象；exc(Exception) 异常对象。
    出参：JSONResponse，统一失败结构，HTTP 500。
    失败行为：记录异常类型到 msg（不泄露敏感堆栈），便于定位又不泄密。
    """
    # 安全审查注释：对外只暴露异常类型，不返回堆栈/路径/配置，防止信息泄露。
    return fail_response("INTERNAL", f"内部错误：{type(exc).__name__}", 500)  # 统一失败

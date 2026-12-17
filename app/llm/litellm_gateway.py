# SPDX-License-Identifier: MIT
"""LiteLLM 模型网关（课程六框架之一 "LiteLLM" 的真实接入）。

设计原则：
1. 与原生 ollama_client.call_model 同构 —— 返回 {"ok","data","reason"}，
   上层 harness 无需任何改动即可切换后端。
2. 延迟导入 litellm —— 框架未安装时只影响本后端，native 路径照常可用。
3. 仍守住红线：模型输出一律当脏数据，返回后由 schema 校验；失败一律降级转人工，
   不重试、不静默通过；think/format 透传，避免 0.8B 思考耗尽 token 导致 content 为空。
"""

from app.core.config import get  # 读取模型配置


def available():
    """探测 LiteLLM 框架是否可用（不发起模型调用）。

    出参：bool，True 表示 litellm 可导入。
    失败行为：导入失败返回 False，不抛异常。
    """
    try:  # 延迟导入，避免框架缺失拖垮服务启动
        import litellm  # noqa: F401  仅探测可导入性
        return True  # 可用
    except Exception:  # 框架未安装
        return False  # 不可用


def call_model_via_litellm(user_text, system_text=None):
    """通过 LiteLLM 网关调用本地 Ollama 模型，返回与原生客户端同构的结果。

    入参：user_text(str) 用户输入；system_text(str) 可选系统提示词。
    出参：dict，{"ok": bool, "data": dict|None, "reason": str}。
    失败行为：任何异常/空输出/坏 JSON 一律 ok=False 降级转人工，与原生路径一致。
    """
    try:  # 延迟导入，框架缺失时走异常分支降级
        from litellm import completion  # LiteLLM 统一补全接口
    except Exception as e:  # 框架未安装
        return {"ok": False, "data": None, "reason": f"LiteLLM 网关不可用：{type(e).__name__}"}  # 降级

    messages = []  # 消息列表
    if system_text:  # 有系统提示词
        messages.append({"role": "system", "content": system_text})  # 系统消息
    messages.append({"role": "user", "content": user_text})  # 用户消息

    model = "ollama/" + get("ollama", "model")  # LiteLLM 的 Ollama 前缀约定
    api_base = get("ollama", "base_url")  # 本地 Ollama 地址，不出网
    try:  # 捕获网关调用失败
        response = completion(  # 统一网关调用
            model=model,  # 模型名（ollama/ 前缀）
            messages=messages,  # 消息列表
            api_base=api_base,  # 本地服务地址
            temperature=get("ollama", "temperature"),  # 低温度
            max_tokens=get("ollama", "num_predict"),  # 输出上限
            timeout=get("ollama", "timeout_seconds", 60),  # 超时
            # Ollama 专有参数经 extra_body 透传：think:false 防思考耗尽 token，
            # format:json 要求结构化输出，二者是本项目红线依赖，必须保留。
            extra_body={
                "think": get("ollama", "think"),  # 关闭思考
                "format": get("ollama", "format"),  # JSON 格式
            },
        )  # 调用结束
    except Exception as e:  # 网关/网络/超时失败
        return {"ok": False, "data": None, "reason": f"LiteLLM 网关调用失败：{type(e).__name__}"}  # 降级

    try:  # 解析模型输出
        content = response.choices[0].message.content  # 取正式输出
    except Exception as e:  # 响应结构异常
        return {"ok": False, "data": None, "reason": f"LiteLLM 响应结构异常：{type(e).__name__}"}  # 降级
    if not content or not content.strip():  # 空输出（疑似思考耗尽 token）
        return {"ok": False, "data": None, "reason": "LiteLLM 输出为空（疑似思考耗尽 token）"}  # 降级
    try:  # 解析 JSON
        import json  # 局部导入
        parsed = json.loads(content)  # 模型输出转结构化
    except Exception as e:  # 坏 JSON
        return {"ok": False, "data": None, "reason": f"LiteLLM 输出非合法 JSON：{type(e).__name__}"}  # 降级
    return {"ok": True, "data": parsed, "reason": "LiteLLM 网关输出已解析，待 schema 校验"}  # 返回待校验

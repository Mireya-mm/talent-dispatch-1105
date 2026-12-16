# SPDX-License-Identifier: MIT
"""运行期配置持久化：试点清单锁定状态落库，服务重启不丢。

背景：锁定动作原先只写内存配置，进程一重启清单就清空，
线上表现为「永远未锁定（整批暂停）」，业务主流程跑不通。
本模块把锁定的岗位清单写进工单库的 app_config 键值表（标准库 sqlite3），
启动时由 main.lifespan 恢复进内存配置；config.yaml 里的 pilot 段仍是初始值。

红线说明：这里只存「核对系统自己的试点范围」，不写回任何业务单据。
"""

import sqlite3  # 标准库 SQLite
from app.core.config import ROOT, get  # 读配置与仓库根

_KEY_PILOT = "pilot.position_list"  # 试点清单的存储键（固定）


def _path():
    """解析工单库路径（与 task_store 同库，保持存储面最小）。

    入参：无。
    出参：Path 绝对路径。
    失败行为：无（纯路径拼接）。
    """
    from pathlib import Path  # 局部导入路径库
    rel = get("workflow", "db_path", "data/workflow.db")  # 读配置路径
    p = Path(rel)  # 路径对象
    return p if p.is_absolute() else ROOT / p  # 相对拼仓库根


def _connect():
    """建立工单库连接（行按列名访问，键值表幂等建表）。

    入参：无。
    出参：sqlite3.Connection。
    失败行为：文件不存在时建空库。
    """
    p = _path()  # 取路径
    p.parent.mkdir(parents=True, exist_ok=True)  # 建父目录
    conn = sqlite3.connect(str(p))  # 连接（不存在则建）
    conn.row_factory = sqlite3.Row  # 按列名访问
    conn.execute(  # 幂等建键值表
        "CREATE TABLE IF NOT EXISTS app_config (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
    )  # 建表结束
    return conn  # 返回连接


def load_pilot_positions():
    """从库中读取已持久化的试点清单。

    入参：无。
    出参：list[str] 岗位代号列表，无记录返回空列表。
    失败行为：表不存在/值损坏按空清单降级，不阻塞启动。
    """
    try:  # 库可能尚未初始化
        conn = _connect()  # 连接
        try:  # 查询
            row = conn.execute("SELECT v FROM app_config WHERE k=?", (_KEY_PILOT,)).fetchone()  # 单行
            if not row or not row["v"]:  # 无记录
                return []  # 空清单
            import json  # 局部导入
            data = json.loads(row["v"])  # 反序列化
            return [str(x) for x in data] if isinstance(data, list) else []  # 只接受列表
        finally:  # 无论成功失败
            conn.close()  # 关闭连接
    except sqlite3.Error:  # 数据库异常
        return []  # 降级为空，不阻塞启动


def save_pilot_positions(positions):
    """持久化试点清单（覆盖写，同键只留最新一份）。

    入参：positions(list[str]) 岗位代号列表。
    出参：bool 是否写入成功。
    失败行为：库异常返回 False，由调用方决定是否提示，不让锁定动作整体失败。
    """
    import json  # 局部导入
    try:  # 写库
        conn = _connect()  # 连接
        try:  # 覆盖写
            conn.execute(  # 先删后插，保证同键单行
                "INSERT OR REPLACE INTO app_config(k,v) VALUES(?,?)",
                (_KEY_PILOT, json.dumps(list(dict.fromkeys(positions)), ensure_ascii=False)),  # 去重后存
            )  # 写入结束
            conn.commit()  # 提交
            return True  # 成功
        finally:  # 无论成功失败
            conn.close()  # 关闭连接
    except sqlite3.Error:  # 数据库异常
        return False  # 失败但不抛

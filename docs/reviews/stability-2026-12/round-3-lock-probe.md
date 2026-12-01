# 真实 Desktop 锁冲突探测记录

日期：2026-12-01
环境：Windows 11，COMSOL 6.4，MCP server 2036，目标文件 `out\热传导_带孔板.mph`。

## 场景 1：独立 Desktop 打开同一文件

脚本：`out\probe_desktop_lock.py`

1. MCP 连接 2036，选中 `热传导_带孔板`；
2. `comsol.exe <target>` 启动独立 Desktop，等待 25s；
3. `comsol_save(path=target, backup=True)`。

结果：`ok=true`，`save_succeeded=true`，`backup_created=true`，保存成功。未触发锁。

## 场景 2：client-server Desktop 打开同一模型

脚本：`out\probe_client_lock.py`

1. MCP 连接 2036，选中 `热传导_带孔板`；
2. `comsolmphclient -server localhost -port 2036 -open <target>`，等待 25s；
3. `comsol_save(path=target, backup=True)`。

结果：`ok=true`，`save_succeeded=true`，`backup_created=true`，保存成功。未触发锁。

## 结论

- 在当前 COMSOL 6.4 配置下，两种 Desktop 打开方式都**没有阻止 MCP 保存**，`SAVE_LOCKED` 未复现。
- 之前遇到的「文件已被其他模型锁定」可能依赖 Desktop 的编辑状态/保存顺序，未形成稳定复现条件。
- 因此 `SAVE_LOCKED` 分类保留为**基于异常文本的兜底**，不标记为“已真实验证”；发布文档按未验证说明。
- 两次探测都确认：生成备份后目标文件仍存在且大小正常（2195089 bytes）。

## 清理

脚本只 `taskkill /PID <本次启动的 pid> /T /F`，没有关闭用户已有的 COMSOL 进程。

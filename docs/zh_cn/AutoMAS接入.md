# MGA 的 AutoMAS 托管

本方案使用 AutoMAS 的 MFW 托管，直接执行 MGA 的资源和 Agent。已在本机 AutoMAS v5.6.1 的配置接口上验证。

## 当前配置

- 托管名称：`SD高达-MFW自动托管`。
- 控制方式：`安卓端`，资源：`国际服`。
- 模拟器：AutoMAS 已登记的 MuMu，实例 `0`。
- `全套日常`：从 MGA 保存的配置导入，包含 19 个任务条目，保留重复任务及其独立选项。
- `启动检查` 默认关闭，依次执行自动修补、启动加速器、启动游戏和游戏唤醒。缓存修补命令和首启成功的判定见 [MuMu 12 冷启动恢复方法](MuMu冷启动恢复.md)。
- 运行上限：120 分钟；最多尝试 3 次；关闭项目自动更新。

## 本机固定实例启动

本机 MGA 固定连接 MuMu 实例 `0`（`127.0.0.1:16384`）。旧的通用托管「SD高达」
使用的 `MGA.exe` 现为启动器：先启动实例 0，等待 Android 启动完成、ADB 和显示服务
就绪后才运行 `MGA.gui.exe`。手动双击 `MGA.exe` 或 `启动MGA.cmd` 使用同样的检查；
等待失败则停止，最多等待 180 秒。

MGA 的两个现有任务配置关闭指纹匹配、连接失败自动检测和刷新后自动连接，保留固定
ADB 路径及地址。不要直接启动 `MGA.gui.exe`，也不要恢复自动检测设置；启动器检测到
设备锁被改动时会拒绝启动。

两个 MFW 托管（全套日常和角色要求）也均固定到实例 0，已填写同一 ADB 路径及地址。
本机工具 `tools/automas/pin_mga_device.py` 可重新应用并读回校验这三个已有托管的连接配置，
修改前保存 `backup/automas-device-lock-*/scripts.json`，不运行游戏任务。

仅添加 AutoMAS 的“脚本前任务”不能保证失败时拦截后续启动；通用托管使用上述启动器
执行失败拦截。无需关闭实例 1，也不会重启或断开它的 ADB。

AutoMAS 先启动模拟器和所选加速器，然后按原任务顺序启动游戏、唤醒游戏并执行日常。游戏包名字段在本方案中填的是加速器包名，以保持加速器先于游戏启动；实际游戏由 MGA 的“启动游戏”任务拉起。

## 第一次使用

1. 打开 AutoMAS 的托管管理，找到 `SD高达-MFW自动托管`。
2. 暂时关闭 `全套日常`，只启用 `启动检查`。
3. 手动运行一次，确认模拟器、Agent 和游戏主页面都正常。
4. 关闭 `启动检查`，启用 `全套日常`，运行完整任务。
5. 完整流程通过后，再加入你的定时队列并选择运行时间。

配置工具只创建托管和准备运行环境，不运行游戏任务，也不创建定时队列。旧的通用脚本托管仍然存在；安排队列时只选要使用的那一份。

## 配置和更新工具

先运行 AutoMAS，然后双击项目根目录的 `配置AutoMAS.cmd`。工具通过本机 HTTP API 保存配置；不要在 AutoMAS 运行时直接替换它的 `ScriptConfig.json`。

也可以在 PowerShell 中运行：

```powershell
# 检查接口、模拟器及任务，生成预览方案。
.\python\python.exe -B .\tools\automas\setup_mga_automas.py

# 创建托管；再次执行会复用本工具记录的托管和用户。
.\python\python.exe -B .\tools\automas\setup_mga_automas.py --apply

# 修改 MGA 的流水线、图片或 Agent 后，同步到 AutoMAS 运行副本。
.\python\python.exe -B .\tools\automas\setup_mga_automas.py --apply --refresh
```

重新导入项目资源不会重新导入用户任务队列；修改任务勾选和选项，请在 AutoMAS 的用户配置中进行。需要再次从 MGA 导入任务时，使用 AutoMAS 的“导入已有配置”功能。

多个 MuMu 或其他实例可显式指定：

```powershell
.\python\python.exe -B .\tools\automas\setup_mga_automas.py --apply --emulator-id "AutoMAS 中的模拟器 UUID" --emulator-index 0
```

## 输出文件

- `config/automas-mga-mfw-plan.json`：本轮配置方案。
- `config/automas-mga-mfw-script.json`：已从 AutoMAS 读回的托管导入文件，包含两个用户及任务选项。
- `config/automas-mga-mfw-state.json`：本工具创建的托管及用户 ID，用于避免重复创建。
- `config/automas-mga-environment.json`：MaaFramework 和 Agent 环境准备结果。
- `backup/automas/`：再次配置前保存的本托管配置。

AutoMAS 在自己的副本中运行 MGA。源码目录更新后，需要重新导入副本才能生效。

AutoMAS 按项目版本号维护共享副本。修改项目内容后，应递增 `interface.json` 的 `version`；同版本重导可能继续使用组里的旧版本。本工具会检查实际副本的 interface 内容，不一致时明确报错。

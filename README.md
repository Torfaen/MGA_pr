# MGA

基于MAAfw的自动化项目，用于完成SD高达永恒的任务自动化。

启动时遇到「数据读取错误」，参见 [MuMu 12 冷启动恢复方法](docs/zh_cn/MuMu冷启动恢复.md)。

## 目前已实现功能

1. 每日任务自动化
2. 困难扫荡自动化
3. 材料本自动化
4. 自动困难关卡战斗(指定次数刷取)
5. GP获取自动化
6. 大师联盟（简中 16:9 横屏，需游戏内验证）

大师联盟可从主页、联盟页或对手列表启动，固定按第 3、2、4、1、5 位挑战。
若启动时已经在对战准备页，会先返回对手列表重新确认目标，再进入挑战流程。
若启动时已有战斗在进行，会接续 SKIP 和结算，再从列表确认下一名对手，不再次发起该场挑战。
默认关闭自动编制与刷新；启用刷新后，仅在五人均已挑战时变更明确败北的对手，
会舍弃目标积分。次数未知时等待，次数耗尽时结束，不购买次数。临时断线、加载或
识别失败会保留本次运行的状态；可随时中止。重启任务会建立新的会话。
晋级继续提示最多自动处理三页；识别到关卡数据下载标题、正文和按钮后自动确认下载，
等待弹窗消失并保留已发送的挑战记录，同一下载弹窗不重复点击。未知弹窗仍需手动处理。
实现位于 `agent/MasterLeague.py`、`agent/master_league_state.py` 与
`assets/resource/pipeline/大师联盟.json`。模板已按 Maa 的 720p 坐标适配；
`tools/prepare_master_league_assets.py` 可从本地 GGEA 发布目录重新导入游戏截图模板，
运行时不依赖 GGEA 程序或其 .NET/OCR 组件。

大师联盟现以可调试节点链执行：初始化 → 页面轮询 → 读取对手列表 → 点击对手 →
点击对战 → 观察对战准备 → 点击挑战 → 点击 SKIP → 点击结算返回。
各个点击均为 Pipeline 原生 `Click`；Python 回调只读取一次状态、选择分支或记录结果，
没有接管主流程的长循环。每名对手的积分、胜负、刷新 ROI 和选中位置都在 JSON 内。

在 MaaDebugger 中加载 `assets/resource`，运行 `tools/start_maadebugger_agent.cmd`，
Agent Identifier 填 `mga-debug-role`，连接后从 `大师联盟入口` 执行。
调整识别时可单独测试 `大师联盟_对手3积分`、`大师联盟_挑战次数` 等节点；
完整流程不要直接以点击节点为入口，因为 Pipeline 入口会先执行自身动作。
自动编制和刷新分别由 `大师联盟_自动编制配置`、`大师联盟_刷新配置` 的 `enabled` 控制。

也可在项目目录直接调用本地 Framework 实测：
`python\python.exe -X utf8 tools\run_master_league.py`。
请先停止 MaaDebugger 中的运行任务，避免同时操作同一设备。脚本默认连接 MuMu
`127.0.0.1:16384`，可通过 `--adb`、`--address` 指定其他设备；`--capture-only`
只连接并截图，默认使用 MaaTouch，`--input-method adb` 可改用 ADB 点击，
`--auto-formation` 启用自动编制。实测始终关闭刷新，默认最多运行
900 秒；节点日志和点击前截图保存在 `.tmp/master-league-live/时间戳/`，在该目录
创建名为 `stop` 的文件即可停止本次实测。

## 交付机体立绘匹配

“主要获得方式”弹窗中的机体立绘使用 SIFT 局部特征、几何一致性和对应位置的颜色检查识别，
支持游戏显示框裁掉立绘边缘的情况。画面按 Maa 标准 1280×720 坐标处理；匹配结果
必须满足缩放、旋转、内点比例和分布范围要求。多个不同棋子通过检查时会报目标不唯一，
不会仅凭最高分选择机体。

特征缓存使用独立的 `how-to-get-sift-v1` 版本，素材或提取算法变化后自动重建。
可以在任务开始前运行 `python\python.exe -X utf8 agent\build_delivery_portrait_cache.py` 预生成缓存，
追加 `--force` 可强制重建。首次生成可能需要几十秒，后续任务复用缓存。
开发用 Python 需安装 `requirements.txt`，其中包含 `opencv-python-headless`；发布包自带依赖。
更新代码后需要重启 Agent。旧的 `portrait_min_score`、`portrait_min_margin` 不再用于交付识别；
新参数为 `portrait_min_inliers`（默认 12）和 `portrait_min_inlier_ratio`（默认 0.60）。

回归检查：`python\python.exe -X utf8 -m unittest discover -s tests -p test_portrait_features.py -v`。

## 后续预计追加功能(无序)

1. 角色委托自动化

## 使用须知

1. 本项目开发人员有限,功能实现进度缓慢
2. 使用手册还在编写中

本机的 `MGA.exe` 和 `启动MGA.cmd` 均先启动 MuMu 实例 `0`，等待 Android 完成启动、
`127.0.0.1:16384` 的 ADB 与显示服务就绪，再打开 MGA。等待上限为 180 秒；
启动或连接失败就停止，不会选择其他已经运行的模拟器。原界面程序保留为 `MGA.gui.exe`，
请通过上述两个入口启动。

启动设置位于 `config/mga-launcher.json`。两个现有任务配置均记住固定 ADB 地址，关闭指纹匹配、
连接失败自动检测、刷新后自动连接，以及自动重启 ADB。启动脚本会检查设备锁配置；
发现配置被改回自动检测或其他地址时拒绝启动。只对 MGA 子进程设置 ADB 路径和
`ANDROID_SERIAL`，不修改系统环境变量。`MGA.exe --prepare-only` 只准备实例 0，不运行游戏任务。

`MGA.exe` 启动器源代码位于 `tools/MgaLauncher/Program.cs`；使用 Windows 自带的
`.NET Framework` C# 编译器构建，引用 `System.Windows.Forms.dll` 和 `System.Web.Extensions.dll`。

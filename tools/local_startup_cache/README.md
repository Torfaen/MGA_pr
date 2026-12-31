# MuMu 0 启动资源本机恢复候选

该工具只适用于本机的 MuMu 0、游戏 2.8.1（26111700）和已归档的简中主清单。托管任务不会自动调用。工作区的 `data/` 存放已验证的官方资源与 ACL 辅助程序，已从 Git 排除。

在仓库根目录运行。第一条仅在本机验包，第二条读取已停游戏的缓存，第三条才会按需补齐。

```powershell
.\python\python.exe tools/local_startup_cache/restore.py verify
.\python\python.exe tools/local_startup_cache/restore.py preview
.\python\python.exe tools/local_startup_cache/restore.py apply
```

默认检查原生成功启动时的 574 份普通表、7 份预制 SQLite、140 份简中表及语言清单。另存的 7 份官方普通输入用于客户端重建 SQLite，健康实例可以没有它们；诊断明确需要时，可在 `preview` 和 `apply` 后同时加 `--include-fallback-inputs`。本机生成的 `.local.db` 没有官方文件摘要，工具不会分发。

检查可选输入时，若游戏尚未创建某张表的父目录，工具报告具体目录并跳过该输入。已有父目录中缺失的文件仍进入补齐计划。常规资源父目录缺失、目录不可遍历或路径含符号链接时会报错。

目标固定为本机 MuMu 的 `127.0.0.1:16384`。操作前会校验安装时间、应用 UID、版本、base 与 arm64 APK 摘要、主清单文件名与摘要，以及已存在的简中清单。写入前再次检查安装记录、当前清单、游戏已停和目标父目录，遇到已有异内容文件或其他语言清单会报错。普通表和预制库的正式父目录须已由游戏建立。简中缓存沿用实机验证过的独立暂存、按游戏 UID 设置 POSIX ACL、原子无覆盖发布和回读流程。发生中断后可重新预览，已验证通过的现件会保留。

允许的安装记录如下。整个恢复过程须保持同一条记录。两条记录均限定游戏 UID `10049`、主清单 SHA-256 `bfdcde3d…ba47` 及简中清单 `96c068ac…3773`。完整 APK 摘要保存在 `installation.py`。

| 本机安装时间 | 整包 SHA-256 前缀与约束 |
| --- | --- |
| 2026-11-19 17:04:25 | base `2d29a08e`、arm64 `aaedf8b6`。原始记录仅保留这两份整包摘要。 |
| 2026-11-26 16:06:22 | Google Play 安装者 `com.android.vending`、base `f9903fc6`、arm64 `33ffc088`、Unity 数据包 `9686a7b0`。 |

在第二次安装进入 RANK73 后，已从实机读取并核对两份清单的完整摘要、UID 和三份 APK。新旧 base 的 Unity 元数据与全部 DEX、arm64 内的全部原生库逐字节相同。先前同版本的 Unity 数据包未留存，当前安装单独固定其完整摘要。其他原地重装、其他安装者或新版本须重新核验。

主清单没有记录简中清单的版本。若设备上的简中清单本身已消失，仍可预览；实际补齐前，须从当前官方游戏流程独立取得简中清单，使用 `apply --current-language-catalog <当前清单文件>` 核对同名与同摘要。旧快照无法证明当前线上语言版本，新清单不同则应保留游戏的原生下载流程。

本次本地归档以 15:09 首页快照为来源。唯一缺失的普通原件 `m_map_npc_setting` 使用此前从官方 CDN 留存的原始容器，已校验其内容 SHA-256 与主清单 `hash` 完全一致。语言和普通文件均只按清单路径读取。若要在本机重新归档需显式提供来源目录、已验证的本地 CDN 备份及原辅助程序。已有的本机归档受到保护。

```powershell
.\python\python.exe tools/local_startup_cache/restore.py capture --snapshot <成功现场master_data> --cdn-backup <官方原件目录> --acl-tool <本机已验证acl_tool>
.\python\python.exe tests/test_local_startup_cache.py
```

# UnderBranch v0.6.0-rc.1 · Windows x64 离线验收候选

本候选供内部验收。公开分发需完成第三方材料审查与干净 Windows 11 验收。

## 解压和启动

1. 在下载目录对 ZIP 执行 Get-FileHash -Algorithm SHA256，比对同名 .sha256 的第一列。
2. 将 offline ZIP 整体解压到当前用户可写的新目录。也可把 App 与同版本 Runtime 两个 ZIP 解压到同一个新目录。根目录有 Start-UnderBranch.cmd，旁边有 app、underbranch、templates 和 runtime。
3. 双击 Start-UnderBranch.cmd，保持本地服务窗口开启。工作台在系统浏览器中打开。点击「编译环境」确认 Portable 及随包工具路径，使用「校验全部文件」核验运行树。
4. 可运行 Create-UnderBranch-Shortcut.cmd 创建当前用户桌面入口，或加 --start-menu 同时创建开始菜单入口。移动软件后从新位置重建快捷方式。

包内提供 CPython、TeX Live 和 Pandoc。初次启动和编译无需安装这些组件。使用 Windows 自带浏览器或已安装的兼容浏览器。Biber 首次解包可能耗时约一分钟。中文目录编译依赖可写的 ASCII 临时目录和 NTFS 目录联接，非 ASCII 临时根及移动磁盘文件系统尚待客机验证。

## 保留项目和升级

1. 关闭旧工作台。完整备份旧目录的 .underbranch，另备份实际论文文件夹。
2. 将新版本解压至一个不同的空目录。检查完整性。确认无误后关闭新工作台，将备份的 .underbranch 复制到新目录，避免与新建的试验数据混合。
3. 重新启动，从「最近打开」检查内部项目。外部项目保持原路径，如位置已变更则手动重新打开。先用测试项目确认编译和导出，再继续编辑正式论文。保留旧版本及备份用于回退。
4. 整体搬迁时关闭工作台，把软件目录和 .underbranch 一起移动。先检查新位置，再更新旧桌面入口。

各 ZIP 列出 SHA-256 文件清单。Runtime 组件有独立清单供工作台检查。许可和组件清单见 THIRD_PARTY_NOTICES.md、third_party 及组件目录。

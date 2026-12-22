# Windows 10 / 11 安装版

适用于 x64 电脑。双击 `InternAgent-Setup-0.2.0-win-x64.exe` 安装到当前用户目录。安装包包含 Python、Node.js、Bun 和已构建的看板，可离线安装。搜索时需要联网。浏览器辅助操作默认使用本机的 Microsoft Edge。

从桌面或开始菜单打开 InternAgent。启动后默认浏览器会打开本机看板，启动窗口可以最小化。在「今天」设置求职偏好并搜索，或选择「先看演示」体验虚构数据。退出前请确认搜索或表单任务已经结束。

## 数据和升级

- 默认安装目录为 `%LOCALAPPDATA%\Programs\InternAgent`，可从启动窗口点击「打开项目目录」查看。
- 岗位、申请和搜索记录在 `automation\apply_bot\state`，偏好在 `automation\profile\discovery.json`。简历可放在 `cv` 或 `documents` 目录。
- 以前解压的源码版使用它自己的目录。首次安装会创建独立的空岗位库。请保留原目录和备份。两个版本使用同一组本机端口，请轮流启动。
- 升级前先停止服务，备份个人文件，在原位置安装。Windows 设置中的卸载功能按安装清单移除程序，保留岗位库、简历、个人档案和浏览器数据。
- 此构建未经代码签名。核对来源及同名 `.sha256` 文件后使用。

## 从源码构建

在干净的 InternAgent 公开仓库根目录构建。需要 Windows x64、Python 3.12、Node.js 22.13+ 和 npm、Bun 1.4.5 官方 Windows x64 版本，以及系统自带的 .NET Framework C# 编译器和 tar。

```powershell
python packaging/windows/build.py
```

脚本按锁文件安装前端依赖，生成 Next.js standalone 服务，下载并校验 NSIS、Python 嵌入版和 Python 依赖。Node.js 使用 Playwright 自带的运行时。输出的安装包与校验文件位于 `dist`。每次构建使用独立的暂存目录。安装内容通过公开仓库跟踪文件和允许的路径筛选，构建目录请勿作为发布文件上传。

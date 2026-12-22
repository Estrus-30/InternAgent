# InternAgent · 本地实习求职助手

把分散在招聘平台和企业官网的实习机会整理到一个看板里。按方向、城市和实习条件搜索，集中查看新增岗位、职位描述和申请进度。

**[下载 Windows 安装包 · v0.2.0 · 79.2 MiB](https://github.com/Estrus-30/InternAgent/releases/download/v0.2.0/InternAgent-Setup-0.2.0-win-x64.exe)**

适用于 Windows 10 / 11 x64，安装后从桌面打开。无需配置 API Key。

[版本说明与校验文件](https://github.com/Estrus-30/InternAgent/releases/tag/v0.2.0) · [下载源码 ZIP](https://github.com/Estrus-30/InternAgent/archive/refs/heads/main.zip) · [功能指南](automation/README.md)

![InternAgent 岗位看板，包含关键词搜索、城市、远程和混合办公筛选（虚构演示数据）](docs/dashboard.png)

*图中使用虚构的演示数据。真实模式按筛选条件展示结果，大厂和外企优先。演示中的匹配评价和模拟投递只用于体验。*

## Windows 10 / 11 安装包

下载 [InternAgent-Setup-0.2.0-win-x64.exe](https://github.com/Estrus-30/InternAgent/releases/download/v0.2.0/InternAgent-Setup-0.2.0-win-x64.exe) 后，双击安装，再从桌面或开始菜单打开 InternAgent。安装包内置 Python、Node.js 和 Bun，可离线安装。首次安装会创建独立的本机岗位库。用过源码版的用户请保留原目录和数据备份。此版本尚未签名，Windows 可能提示发布者未知。

[安装、升级与构建说明](packaging/windows/README.md)

## 从源码打开图形界面

1. **准备工具**。安装 [Python](https://www.python.org/downloads/)（推荐 3.12，含 Tcl/Tk，Windows 安装时勾选 Add Python to PATH）、[Node.js](https://nodejs.org/)（22.13 或以上，含 npm）和 [Bun](https://bun.sh/)。独立审核浏览器默认使用 [Edge](https://www.microsoft.com/edge/download)。安装后重新打开启动器。
2. **解压 ZIP**。把整个项目解压到自己有写入权限的固定目录。岗位库保存在这里，升级前请备份。
3. **打开启动器**。Windows 双击 **start.cmd**，macOS 双击 **start.command**。在弹出的窗口点击 **安装并打开看板**。首次安装会联网下载依赖到项目的 `.venv` 和 `automation/dashboard/node_modules`，完成后自动打开浏览器。
4. **先体验或开始搜索**。点击 **先看演示** 查看虚构岗位，点击左下角 **返回本机看板** 退出演示。搜索无需上传简历、填写个人档案或配置大模型密钥。
5. **结束使用**。关闭网页后服务仍会运行。任务结束后，在启动窗口点 **停止服务**。下次双击启动文件，点击 **打开求职看板** 即可。

使用源码 ZIP 时，启动器负责安装项目依赖。Python、Node.js 和 Bun 需要提前安装。不提供手机端或托管网站。

## 第一次找实习

| 在哪里操作 | 可以做什么 |
| --- | --- |
| 今天 → 设置求职偏好 | 组合多个方向和城市，例如北京的产品与运营、深圳和杭州的软件开发、广州的设计与市场。按实际计划选择实习条件和招聘来源。 |
| 今天 → 搜索实习岗位 | 首次可选实习僧和一两家企业官网。查看新增、已预览、待核实的岗位，以及各来源的读取情况。 |
| 今天 → 展开岗位 | 阅读岗位描述，核对薪资、学历、每周出勤和实习时长。把值得跟进的岗位保存到岗位库。 |
| 找工作 → 岗位库 | 按公司、岗位、城市或办公方式筛选，打开招聘原文核实是否仍在招。 |
| 投递 | 跟进申请状态和下一步安排。简历由你修改，登录、验证和每份申请的提交都需要本人操作或确认。 |

搜索不会自动投递。辅助填写仅覆盖部分站点，选择文件时网站就可能收到附件。遇到验证或访问限制请暂停，改由本人核对。

## 查看每日新增与截止提醒

在「今天」展开带日期的 **新增汇总**，查看当天多轮搜索发现的实习、可远程数量和临近截止数量。「仅早前发现」的岗位没有出现在最后一轮结果里，请打开原链接核实。次日搜索成功后汇总会更新。

使用 **3 天内截止** 查看今天到未来三天截止的实习，或选择 **缺少 JD** 查看尚缺描述的岗位。看板会标注描述的来源。缓存和列表只能说明曾经读取到信息，请在投递前核实招聘状态。

## 查看远程实习

想找意向城市以外的远程实习，可在 **求职偏好 → 搜索范围** 勾选 **同时搜索全国远程实习**，保存后重新搜索。在「今天」切换 **意向城市** 和 **远程补充**，可分别查看原结果和额外发现的远程岗。两个分组不重复计数。该开关默认关闭，开启后可能增加公开列表查询，详情补查仍共用原有上限。全国补搜只覆盖支持的直读来源，请核实居住地与到岗限制。

在「今天」的实习简报或「找工作」的岗位库中，点击 **只看可远程**，再次点击取消。**混合办公** 单独筛选，可能需要定期到岗。按钮数字按当前列表和其他筛选条件计算，不会发起新搜索或放宽城市限制。

系统根据招聘方字段、标题、地点和岗位描述判断。只有线上面试或未注明办公方式时显示「办公方式待确认」，不会计入可远程。来源可能缺少详情，请阅读原文并向招聘方核实到岗要求。旧岗位读取时自动识别，无需重新入库。

## 哪些数据会离开电脑

| 操作 | 数据去向 |
| --- | --- |
| 查看本机岗位和进度 | 本地 SQLite 与文件 |
| 搜索实习 | 已选招聘网站会收到查询条件 |
| 开启公开搜索补充 | Exa 会收到站点、岗位关键词和城市，默认关闭 |
| 辅助填写 | 招聘网站可能在提交前收到资料或附件，请先核实网址和内容 |

BOSS 直聘和部分受限官网依靠公开索引补充线索，可能没有匹配项。遇到访问限制会停止，不能保证覆盖全部岗位。每日搜索默认关闭。看板的计时器只在服务运行期间工作。

**只在本机使用。** 不要将 4173 和 8765 端口映射到公网。不要上传个人档案、简历、登录目录、备份、截图或数据库。开源仓库只提供程序和示例。[隐私和报告说明](SECURITY.md)

## 启动问题与升级

- **只看到终端或窗口一闪而过**。请确认已完整解压并打开对应系统的启动文件。macOS 若未保留执行权限，在项目目录打开终端运行 `python3 desktop_launcher.py`。如果缺少 Tk，请使用 python.org 提供的安装包。
- **浏览器没有自动打开**。等启动器显示「看板已启动」，再访问 [本机实习发现页](http://127.0.0.1:4173/today?mode=real)。若提示端口被占用，检查是否已经打开看板，避免重复启动。
- **安装失败**。先检查网络和上述工具的版本。重新打开启动器后重试。希望查看详细信息时，可在项目目录执行下面的命令。
- **换电脑或升级版本**。先停止服务并备份。新解压的目录使用独立的数据文件，不会自动加载旧目录里的岗位。请保留旧目录，按[恢复指南](automation/README.md)核对数据后再切换。

<details>
<summary>可选的命令行启动方式</summary>

在项目根目录运行，macOS 将 `python` 替换为 `python3`。

```powershell
python start.py --install
python start.py --check
python start.py
```

保留终端，按 Ctrl+C 停止。改用 Chrome 时，Windows PowerShell 可先执行 `$env:OH_BROWSER="chrome"`，macOS 可运行 `OH_BROWSER=chrome python3 start.py`。Windows 系统计划任务仅适用于 Windows，默认不会注册。

</details>

## 本地备份

在项目根目录打开 PowerShell，用项目虚拟环境执行以下操作。

```powershell
cd automation
..\.venv\Scripts\python.exe -m apply_bot.backup create
```

macOS 在项目根目录进入 `automation` 后，执行 `../.venv/bin/python -m apply_bot.backup create`。

请妥善保管备份。备份不包含独立简历原件、个人资料文件或登录状态。

- [岗位来源、浏览器、定时任务与恢复指南](automation/README.md)
- [个人资料填写说明](automation/profile/README.md)
- [公开索引说明](docs/discovery-agent.md)

## 开发和测试

Python 后端在 `automation/apply_bot`，Next.js 前端在 `automation/dashboard`。企业采集使用 `automation/campus_search.ts` 和 `.agents/skills` 下的 Bun CLI。

```powershell
.\.venv\Scripts\python.exe automation/apply_bot/tests/test_core.py
bun test automation/campus_search.test.ts automation/sync_seen.test.ts automation/dashboard/tests/demo-engine.test.ts
cd automation/dashboard
npm run lint
npm run build
```

在项目根目录执行 `python start.py --prod` 启动已经构建的前端。生产构建也仅供本机使用。欢迎提交不包含个人信息的复现步骤和测试。

## 来源与许可

InternAgent 基于 [JiemsLBJ/offer-harvester](https://github.com/JiemsLBJ/offer-harvester) 和 [MadsLorentzen/ai-job-search](https://github.com/MadsLorentzen/ai-job-search) 二次开发，沿用 [MIT 许可及原作者署名](LICENSE)。企业招聘 CLI 的相关许可见 [LICENSE.career-ops](.agents/skills/company-careers-search/LICENSE.career-ops)。

此版本聚焦本机实习发现和进度管理，保留运行所需的搜索 CLI。上游编辑器命令、排版字体和简历模板不随此版本分发。

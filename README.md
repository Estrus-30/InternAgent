# InternAgent

在自己的电脑上找实习、看完整岗位描述、整理投递进度。你可以先筛上海的数据分析实习，也可以按自己的城市、岗位方向和实习时间设置偏好。

**本地运行 · 默认不定时搜索 · 逐岗确认投递 · MIT**

## 第一次使用

目前主要在 Windows、Python 3.12 和 Microsoft Edge 上测试。安装 [Python](https://www.python.org/downloads/)、[Node.js](https://nodejs.org/)（22.13 或以上，含 npm）、[Bun](https://bun.sh/) 和 Edge。安装后重新打开 PowerShell。

在 GitHub 点击 **Code → Download ZIP**，解压后打开有 `start.py` 的文件夹。在地址栏输入 `powershell` 并回车。也可以通过 Git 下载。

```powershell
git clone https://github.com/Estrus-30/InternAgent.git
cd InternAgent
```

首次运行以下命令。安装程序会联网下载依赖，Python 包安装到项目内的 `.venv`。不会自动生成个人档案或注册系统计划任务。

```powershell
python start.py --install
python start.py
```

之后可直接双击 **start.cmd**。保留终端窗口，按 Ctrl+C 结束服务。浏览器没有自动打开时，访问 [本机实习发现页](http://127.0.0.1:4173/today?mode=real)。

## 从搜索到投递

1. 在 **今天 → 求职偏好** 设置关键词、城市和招聘来源。第一次建议只选实习僧和一两家企业，方便检查网络和搜索结果。
2. 点击 **搜索实习岗位**。程序会联网查询招聘网站，生成本地简报，标注新增岗位、已有岗位和待核实岗位。匹配的岗位均会列出，大厂和外企优先。
3. 展开查看 JD。部分薪资、学历、出勤天数和实习月数从原文提取，请核对原文和招聘有效期。将感兴趣的岗位保存到岗位库。
4. 自己修改简历，在本机看板记录进度。辅助填写仅适用于部分站点，选择文件可能立即上传。登录、验证码和每份申请的最终提交都由你确认。

只看界面可在「我的」切换到演示模式，使用虚构数据。搜索不要求配置简历或大模型密钥。系统不会自动代写简历或批量投递。

## 哪些数据会离开电脑

| 操作 | 数据去向 |
| --- | --- |
| 查看本机岗位和进度 | 本地 SQLite 与文件 |
| 搜索实习 | 已选招聘网站会收到查询条件 |
| 开启公开搜索补充 | Exa 会收到站点、岗位关键词和城市，默认关闭 |
| 辅助填写 | 招聘网站可能在提交前收到资料或附件，请先核实网址和内容 |

BOSS 直聘和部分受限官网依靠公开索引补充线索，可能没有匹配项。遇到访问限制会停止，不能保证覆盖全部岗位。每日搜索默认关闭。看板的计时器只在服务运行期间工作。

**只在本机使用。** 不要将 4173 和 8765 端口映射到公网。不要上传个人档案、简历、登录目录、备份、截图或数据库。开源仓库只提供程序和示例。[隐私和报告说明](SECURITY.md)

## 常用操作

在项目根目录运行 `python start.py --check` 可检查本机环境。若提示找不到 Bun，重新打开终端，确认 `bun --version` 可用。需要 Chrome 时先在 PowerShell 执行 `$env:OH_BROWSER="chrome"`。端口被占用时，先检查是否已打开本机看板。

在 `automation` 目录中可用项目虚拟环境执行以下操作。

```powershell
cd automation
..\.venv\Scripts\python.exe -m apply_bot.backup create
```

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

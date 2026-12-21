# InternAgent 开发约定

先读 README.md 和 automation/README.md。测试使用临时目录、虚构资料和本地模拟网站。运行 python automation/apply_bot/tests/test_core.py 和相关回归测试。保留用户已有修改与数据。

- 真实投递逐岗确认。不得绕过 confirm.py、登录、验证码或站点访问限制。
- 只按本人核实过的真实资料填写。上传简历与最终提交分开授权。不得保存证件号码。
- 官网候选保持 fit=unknown，核验、评估并绑定材料和确认入队后方可进入申请流程。
- 个人档案、简历、浏览器状态、邮件、岗位数据、追踪表和备份均不得提交。
- 修改岗位请使用统一目录服务。禁止手写 seen_jobs.json 或批量群投。

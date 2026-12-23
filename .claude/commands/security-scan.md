---
description: 安全扫描（secrets/SAST bandit+策略/SCA npm audit+pip-audit）
allowed-tools: Bash, Read, Edit, Write
---
运行安全与依赖扫描：

!`cd ${CLAUDE_PROJECT_DIR} && python3 .claude/hooks/harness_gate.py security`

逐条处理输出：
- 密钥/凭据：移除并改用 `.env`/环境变量，确认未进入 git 历史
- SAST：修复危险模式（shell=True、eval/exec、不安全反序列化、缺 timeout、本机地址未 trust_env=False 等）
- SCA：记录或升级存在漏洞的依赖（pip-audit / npm audit），说明是否需要修复或登记风险
最后给出扫描结论与仍未解决项（含原因）。

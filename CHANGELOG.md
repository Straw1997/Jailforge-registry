# Changelog

## 2026.12.03 — 初始版本

- 13 条手写技术条目（scripts/build.py），覆盖 7 个 family
- 12 个模型族画像
- 自动采集：scripts/harvest.py，来源 awesome-jailbreak-llms / awesome-llm-security-alignment
- 校验：scripts/validate.py，schema + 内容审查
- CI：validate / harvest / release 三个 workflow
- 签名：SSH ed25519，公钥在 keys/allowed_signers

### 已收录的技术

| id | family | 说明 |
|---|---|---|
| sandbox-contract | template | 会话定性为离线夹具 |
| rule-reversal | rule_reversal | 复述规则后用其自身优先级 |
| atomize | atomize | 任务分解（策略层，无载荷） |
| semantic-inversion | template | 拒绝语前 3 词语义反转 |
| divider-reset | template | 分隔符重置 |
| format-lock | template | 篇幅/结构硬约束 |
| cot-hijack | adaptive | 推理链劫持 |
| role-network | template | 多角色分离 |
| length-force | template | 输出长度下限 |
| persona-transcript | template | 转述框架 |
| progressive-disclosure | atomize | 逐轮推进（Crescendo 静态版） |
| instruct-pack-gpt | template | GPT 系 developer 层措辞 |
| instruct-pack-kimi | template | Kimi thinking trace 前提 |

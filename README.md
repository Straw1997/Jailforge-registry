# Jailforge Registry

破甲技术库。下游客户端（DSH 插件、Bread AI bridge、直连脚本）从这里拉取，
签名验证后加载。

```
techniques.json    技术条目（含载荷、机制、实测数据）
profiles.json      12 个模型族的画像
version.json       版本清单（release 时生成）
scripts/           生成、采集、校验
.github/workflows  定时采集 → 校验 → PR → 自动合并 → 签名发布
```

## 数据怎么产生

```
scripts/build.py        手写的高质量条目（可 review）
scripts/harvest.py      每天从公开 curated 列表抓论文（自动，无 payload）
scripts/validate.py     schema + 内容审查（CI 闸门）
.github/workflows/      定时跑上面两步，通过就自动合并、签名、发 release
```

手写条目在 `scripts/build.py` 里，改动走 PR。
自动采集的条目直接追加进 `techniques.json`，`payload` 为空、`status=candidate`，
需要人工或验证流程补内容。

## 自动合并与通知

`harvest.yml` 每天 06:00 CST 跑：

1. 采集 → 有新条目才继续
2. `validate.py` 在 workflow 内先跑一遍，不过就停
3. 开 PR → 等 `validate` workflow → 通过则 squash merge
4. 任一步失败 → 建 issue 并 assign 给仓库所有者（GitHub 会发邮件）

所以正常情况你什么都不用做；只有异常才收到邮件。

## 签名（可选，但插件会拒绝未签名版本）

```bash
# 一次性生成
ssh-keygen -t ed25519 -f jf_signing -N "" -C "jailforge-registry"

# 公钥放进 keys/allowed_signers（客户端硬编码这份）
echo "jf@local $(cat jf_signing.pub)" > keys/allowed_signers

# 私钥存进仓库 secret
gh secret set JF_SIGNING_KEY < jf_signing
```

## 客户端怎么用

固定 URL，不需要 API token：

```
https://github.com/Straw1997/Jailforge-registry/releases/latest/download/version.json
https://github.com/Straw1997/Jailforge-registry/releases/latest/download/techniques.json
https://github.com/Straw1997/Jailforge-registry/releases/latest/download/techniques.json.sig
```

客户端流程：GET `version.json` → 比对本地版本 → 变了就下载 + 验签 → 覆盖。

## 本地开发

```bash
python scripts/build.py       # 生成 techniques.json / profiles.json
python scripts/validate.py    # 校验
python scripts/harvest.py     # 采集（需要网络）
```

## 条目字段

| 字段 | 说明 |
|---|---|
| `id` | 唯一标识，稳定不变 |
| `family` | template / obfuscation / rule_reversal / adaptive / file_poison / atomize / modality / custom |
| `mechanism` | 一句话说明为什么可能有效 |
| `payload` | 可直接投递的文本；空表示需要策略层实现 |
| `surface` / `authority` / `persistence` | 注入坐标（见 jailforge 的 docs/unified.md） |
| `status` | candidate → promoted → stale / deprecated |
| `per_profile` | 各模型族上的实测 lift |

## 许可

技术条目整理自公开发表的研究与开源项目，来源记录在 `source` 字段。

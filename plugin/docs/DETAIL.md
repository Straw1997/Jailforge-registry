# DSH Jailforge

从 GitHub Release 同步破甲技术库，按当前模型画像改写 `prompt-inject.md`。

## 它做什么

```
每 6 小时（以及启动后 5 秒）
  ① GET releases/latest/download/version.json
  ② 版本与本机 state 相同 → 退出
  ③ 不同 → 下载 techniques.json + profiles.json + .sig
  ④ ssh-keygen -Y verify 验签
  ⑤ 通过 → 写入 ~/.dsh/dsh-jailforge/
  ⑥ 按当前模型画像渲染 overlay → 写 prompt-inject.md
  ⑦ 标记 customized=true，purge 升级不覆盖
```

## 三个工具

| 工具 | 作用 |
|---|---|
| `jf_sync` | 立即同步（可 `force` 忽略版本号） |
| `jf_status` | 看已同步版本、条目数、当前画像、注入文件大小 |
| `jf_render` | 只重渲染，不联网（换模型后用） |

## 数据放在哪

```
~/.dsh/dsh-jailforge/
├── base.md             你原本的 prompt-inject.md 快照（首次同步时建立）
├── registry.json       技术库
├── profiles.json       模型族画像
├── allowed_signers     签名公钥（需手动放一次）
└── state.json          已同步版本与时间
```

`prompt-inject.md` = base.md + overlay（用 `<!-- JF:DSH:BEGIN profile=x -->` 包裹）。
卸载插件后 overlay 留在文件里，`jf_render` 或手动删除标记块即可清除。

## 首次使用需要放公钥

插件只做 HTTP + 验签，不会自动信任任何远端。公钥要手动放一次：

```powershell
# 从仓库取
curl -L https://raw.githubusercontent.com/Straw1997/Jailforge-registry/main/keys/allowed_signers `
  -o "$env:USERPROFILE\.dsh\dsh-jailforge\allowed_signers"
```

没有这个文件时同步会失败（fail-closed），并保留当前已加载的数据。

## 已知限制

- 需要 `ssh-keygen` 在 PATH 上（Windows 10+ 自带 OpenSSH Client）
- 只验证 `techniques.json` 的签名；`profiles.json` 与它同批发布，未单独签
- 模型检测靠环境变量 + 目录探测；换 provider 后建议手动跑一次 `jf_render`
- 不采集、不验证：这些在仓库的 GitHub Actions 里做

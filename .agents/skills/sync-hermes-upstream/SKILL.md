---
name: sync-hermes-upstream
description: >-
  同步远端 Hermes Agent 官方主线程（upstream/main, NousResearch/hermes-agent）的代码到本 fork，并合并进
  migrate/custom-features-v2 定制分支，使 v2 成为「最新 Hermes 代码 + 本地自定义功能」的完整项目。
  用户说「同步 Hermes」「拉上游代码」「更新上游 main」「和官方主线程同步」「sync upstream」、
  「把 Hermes 最新代码合进来」等，一律使用本 skill。即使只提到「上游更新」「跟官方对齐」
  也应触发本 skill——这是本仓库周期性的必要维护操作。本 skill 同时包含代理绕行、行尾归一化、
  冲突解决启发与验证环节等全部踩坑经验，请完整执行而不是只做 fetch+merge 两件事。
---

# 同步 Hermes Agent 上游到本地定制分支

## 目的与背景

本仓库是 `NousResearch/hermes-agent`（官方 Hermes Agent）的 fork，额外维护了一套自定义功能
（Office 预览、能源审计、MCP 增强等），集中在定制分支 `migrate/custom-features-v2` 上。

同步目标是让 `migrate/custom-features-v2` 始终 = **最新上游代码 + 本地自定义功能**：

```
官方 upstream/main ──fetch──▶ 本地 main（快进, 与官方完全一致）
                                    │
                                    ▼ merge
                              migrate/custom-features-v2 = 最新上游 + 30+ 自定义
```

> **为什么先同步 main 再合并进 v2？**
> 本地 `main` 的 upstream 配置就是 `upstream/main`，快进合并即可干净追平官方，无历史改写；
> 之后把 `main` merge 进 v2，一次解决全部冲突。若直接 merge upstream 进 v2 而不同步 main，
> main 会一直停留在旧基线，下次还要重复合并。

## 分支拓扑（本仓库现状）

| 分支 | 性质 |
|------|------|
| `main` | 本地主干，跟踪 `upstream/main`，应始终与官方一致 |
| `migrate/custom-features-v2` | 当前定制线，最活跃，工作在此分支 |
| `migrate/custom-features` | 旧的 v1 定制线（基于过时上游），已不再维护，可忽略/删除 |
| `custom/main` | 历史线头，非维护分支 |

## 同步完整流程

### 1. 前置检查

```bash
git status --short
```
- 必须工作区干净才能开始；有未提交改动先让用户处理。
- 确认当前分支（`git branch --show-current`），通常应在 `migrate/custom-features-v2`。

### 2. 网络/代理处理（本机重要踩坑）

本机 git 全局配置了 `http.proxy=http://127.0.0.1:7897`，该代理对 git 的 libcurl CONNECT
隧道**经常卡死或不可用**。先探测连通性再选路径：

```bash
# 直连可用时（最可靠）：绕开全局代理
curl -sS -o /dev/null -w "%{http_code}" https://github.com   # 返回 200 则直连可用
env -u HTTPS_PROXY -u HTTP_PROXY -u ALL_PROXY \
  git -c http.proxy= -c http.version=HTTP/1.1 fetch upstream main
```

- 若直连 200 → 一律用上面的 `-c http.proxy=` 直连（不要用 HTTPS_PROXY 环境变量或 socks5h，
  它们在本机常超时）。
- 若直连不通才尝试 `HTTPS_PROXY=http://127.0.0.1:7897` 或 `-c http.proxy=socks5h://127.0.0.1:7897`。

> fetch 中途被超时中断会残留 `.git/shallow.lock`，报 `File exists` 时先 `rm -f .git/shallow.lock` 再重试。
> 建议不要加 `--depth=1` 浅拉，避免引入 shallow 状态。

### 3. Fetch 两个远端

```bash
env -u HTTPS_PROXY -u HTTP_PROXY -u ALL_PROXY \
  git -c http.proxy= -c http.version=HTTP/1.1 fetch upstream main
env -u HTTPS_PROXY -u HTTP_PROXY -u ALL_PROXY \
  git -c http.proxy= -c http.version=HTTP/1.1 fetch origin main
```

### 4. 评估差距（先看规模再动手）

```bash
git rev-list --count main..upstream/main        # 落后官方几个提交
git log --oneline HEAD..upstream/main | head -20 # 看新提交内容
git rev-list --left-right --count main...origin/main  # 本地 main 与 fork 的差距（通常本地领先=未推送）
```
- 落后 0 说明已同步，无需继续，直接告知用户。
- 记录落后数量与新提交的类型分布（fix/feat/docs…），合并后汇报用。

### 5. 快进本地 main 到官方

```bash
git checkout main
git merge --ff-only upstream/main
```
- 由于 main 是 upstream 的严格祖先，应能纯快进，无冲突。
- 若 `--ff-only` 失败说明 main 有官方没有的提交，先停下来分析，不要强推。

### 6. 行尾归一化检查（快进后）

上游有强制全源文件 LF 的 `.gitattributes`（`text eol=lf`），本机 `core.autocrlf=true`，
快进后可能出现"幻影 diff"（整文件因行尾变化显示为 modified）：

```bash
git status --short | head
```
- 若只有 `??`（未跟踪，如 `.omc/` `.ccg/` `bin/` 等本地工具目录）→ 正常，忽略。
- 若有大量 `M`（tracked 被改）→ 执行 `git add --renormalize .`，有实际变化则补一个
  `chore: normalize line endings` 提交。

### 7. 合并 main 到定制分支

```bash
git checkout migrate/custom-features-v2
git merge main -m "Merge upstream main (Hermes agent) into migrate/custom-features-v2"
```
- 预期冲突集中在**两边都改动的重叠文件**。先看冲突面：
  ```bash
  git diff --name-only --diff-filter=U        # 冲突文件
  grep -rn '^<<<<<<<\|^>>>>>>>' --include='*.py' --include='*.ts' --include='*.tsx' . | grep -v node_modules
  ```

### 8. 冲突解决启发式（本仓库自定义功能的关键）

每个冲突文件都先 `git show HEAD:file` 和 `git show main:file` 对照两侧，再决定：

- **自定义功能必须保留**：Office 预览/编辑、能源审计、MCP 增强等是我们独有，上游没有，
  冲突时把我们这侧的分支/代码块完整保留。
- **上游新逻辑优先采用**：同一功能上游已重写/重构时（如 agent-browser 改为 npx 懒加载，
  取代旧的 node_modules 本地 npm install），采用上游新版 + 把我们的自定义分支插回。
  典型例子：`hermes_cli/tools_config_post_setup.py`（上游已从 `hermes_cli/tools_config.py`
  拆出的独立模块）的 `_run_post_setup`——保留我们的 `officecli` 分支
  （`_post_setup_officecli`），agent_browser 分支用上游新版。
- **静默合并丢改动（必须主动查）**：若一个文件**双方都改过但不是逐行冲突**，Git 会自动合并，
  可能把我们的 hunk 悄悄吃掉、只留上游文本，**冲突列表里根本看不到**。
  实例：`chat-messages/parts.ts` 中加粗剥离修复（`71934aca01`）给
  `MEDIA_LINE_RE`/`MEDIA_TAG_RE` 加的 `[\`"'*_]{0,3}` 前缀，被上游的同名正则整行覆盖——
  测试留了下来、实现没了，表象是"合并前就失败的测试"。
  对策：合并后除跑测试外，对**上游也改过的 fork 关键文件**补一次功能性 diff
  （`diff -w -B <(git show <fork-ref>:file) file`），确认 fork 的关键正则/分支仍在；
  遇到失败测试先建 pre-merge worktree 比对，并区分两种情况：
  **既有失败**在 pre-merge 同样失败，**静默丢失**则是"fork 曾修好过、如今没了"。
  后者必须按 fork 原意恢复实现，而不是把测试改成迁就现状。
- **改名 ≠ 删除**：上游可能把组件/文件改名（如 `TemplateChips`→`SuggestionPills`），
  但我们的同名组件是**不同功能**，两者都要保留。用 `git ls-tree --name-only HEAD <dir>`
  与 `git show <commit>:file | grep export` 确认是否是同一组件，别误删。
- **依赖文件**（`package-lock.json`、`pyproject.toml`、`uv.lock`）：保留本地自定义依赖 +
  合入上游新增；`package-lock.json` 冲突优先取一侧后 `npm install` 重新生成。
- **i18n**（`en.ts`/`zh.ts`/`ja.ts` 等）：本地自定义文案保留，同时合入上游新 key。
- **`.gitattributes`**：上游通常是本地超集，直接采用合并结果。

### 9. 验证（合并后必须做）

```bash
# a) 语法/冲突标记
git status --short                                # 干净
grep -rn '^<<<<<<<' --include='*.py' --include='*.ts' --include='*.tsx' . | grep -v node_modules
python -m py_compile <改动的.py文件>               # 语法
# b) 桌面端类型检查（三个 tsconfig）
cd apps/desktop && npm run typecheck
# c) 高价值自定义特性测试（Office 等, 风险最高）
cd ../.. && python -m pytest tests/tools/test_office_preview_server.py -q
python -m pytest tests/tools/test_office_editor_tool.py tests/tools/test_office_preview_api.py -q
```
- 全量 pytest 在本机**不可靠**：缺失可选依赖（`acp`/`teams`）、网络挂起测试、
  Windows 下 pytest 对 PosixPath traceback 崩溃（INTERNALERROR）会导致收集中断/报告丢失。
  判断失败是否为合并引入的办法：**在合并前提交上跑同一命令对比失败密度**——两遍一致即
  环境固有，非合并回归。
  ```bash
  git worktree add /tmp/premerge HEAD~1 && cd /tmp/premerge && python -m pytest <同参数> ; cd - && git worktree remove /tmp/premerge --force
  ```

### 10. 收尾汇报

- 汇报：`main` vs `upstream/main` 落后/领先数（应为 0/0）；v2 vs upstream 落后/领先数
  （应为 0/31 之类）。
- **推送 origin 必须等用户明确确认**，默认不推。本地 main 通常领先 fork 的 origin/main
  上千提交，属正常（从未推送），推送是干净的 fast-forward。

## 回滚预案

- merge 半途解决不了 → `git merge --abort` 整体回退（工作区干净、无历史改写）。
- main 快进无破坏性（仅前移引用）。

## 记忆锚点

- 本机 GitHub 访问代理问题与绕行方式见记忆 `git-proxy-push-workaround`。
- 本机桌面端以 `HERMES_DESKTOP_HERMES_ROOT` 启动（见记忆 `hermes-desktop-python-bootstrap`）。

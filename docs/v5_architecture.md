# Novel Speaker V5 - 证据优先架构

## 核心问题分析

| 项目 | 准确率 | 关键缺陷 |
|------|--------|----------|
| opencode-novel-loop | ~90% | 对话独立，无记忆 → 上限受限 |
| novelSpeakerV4 | ~83% | 记忆污染 → 错误级联 |

## 设计原理

### V4 失败根因：Labeler 同时当运动员和记分员

```
V4 流程: Labeler 标注 → Labeler 写 CharacterState → CharacterState 污染后续标注
问题: 错误自增强、无法隔离
```

### V5 核心原则：写内存的权力不属于 Labeler

```
V5 流程: Labeler 标注 → SearchAgent（条件触发）找证据 → EvidenceVault 存证据 → 下一轮用证据
关键: 证据必须可溯源（有行号引用），Labeler 只读不写
```

## 架构总览

```
                        ┌─────────────────────┐
                        │    Orchestrator      │  每轮一个对话
                        │  (编排 + 条件触发)     │
                        └──┬──────┬──────┬─────┘
                           │      │      │
              ┌────────────▼──┐ ┌─▼──────▼──────┐
              │   Labeler     │ │  SearchAgent   │  ← 条件触发
              │  (2 tools)    │ │  (3 tools)     │     仅在Labeler用了
              │  read_novel   │ │  deep_search   │     临时名称时
              │  search_novel │ │  find_identity │
              └───────────────┘ └───────┬────────┘
                                       │
                              ┌────────▼────────┐
                              │  EvidenceVault   │  ← 只存"有原文引用"的事实
                              │  verified(有引用) │
                              │  candidate(推理)  │
                              │  由SearchAgent写  │
                              └─────────────────┘

          ┌─────────────────────────────────────────┐
          │              ShortMem                    │  ← 只记最近20轮对话对
          │  L23「…」→ 赫萝 | L24「…」→ 罗伦斯       │     不记推理过程
          │  (纯事实，不含reasoning)                  │
          └─────────────────────────────────────────┘
```

## 组件职责

### 1. EvidenceVault (证据库)

**谁写？** 只有 SearchAgent 可以写入
**写什么？** 从原文中找到的证据，必须附带行号引用
**格式：**
```json
{
  "赫萝": {
    "aliases": ["贤狼赫萝"],
    "status": "verified",
    "evidence": [
      {"text": "咱的名字是赫萝", "line": 42, "type": "self_intro"}
    ],
    "introduction_line": 42,
    "last_seen_line": 156
  }
}
```

**两个置信级别：**
- `verified`：SearchAgent 在原文中找到直接证据（自我介绍、旁白说明等）
- `candidate`：基于推理得出（如"女孩"连续出现在赫萝附近→推测是赫萝）

**关键规则：** Labeler 读取 EvidenceVault 时，verified 和 candidate 分开显示，让 Labeler 自己判断

### 2. Labeler (标注员)

**工具：**
1. `read_novel_lines(start, count)` — 读取原文任意行
2. `search_novel(keyword, context_lines=1)` — 在原文中搜索关键词

**输出：**
```
<answer>角色名</answer>
<reason>推理过程（中文）</reason>
<discovery>（可选）标注过程中发现的新身份证据</discovery>
```

**不做的事：**
- ❌ 不写任何状态
- ❌ 不输出 XML state_update
- ❌ 不负责记忆管理

### 3. SearchAgent (调查员)

**触发条件：** Labeler 使用了临时名称（少女、女孩、少年、老人等）

**工具：**
1. `read_novel_lines(start, count)` — 共享
2. `deep_search_identity(temp_name, around_line)` — 搜索身份线索
3. `find_all_references(name)` — 全文搜索某角色名

**输出：**
```json
{
  "found": true,
  "character": "赫萝",
  "aliases": ["贤狼赫萝"],
  "evidence": [{"text": "咱的名字是赫萝", "line": 42, "type": "self_intro"}],
  "status": "verified"
}
```

### 4. ShortMem (短期记忆)

- 只存最近 20 轮：`(行号, 对话原文, 说话人)`
- 不存 reasoning（防止错误推理污染）
- 用于帮助 Labeler 感知对话流（谁在跟谁说话）

### 5. TokenTracker (上下文窗口追踪)

```
每轮记录:
  Labeler:  prompt_eval_count, eval_count, total
  SearchAgent: (条件触发时记录)
  累计: total_tokens_consumed
  
输出到 label_log.jsonl，同时每100轮打印汇总
```

### 6. Orchestrator (编排器)

**每轮流程：**

```
1. 获取当前对话 (line_num, text)
2. 读 ShortMem (最近20轮)
3. 读 EvidenceVault (当前活跃角色及其证据)
4. 读原文 ±40 行作为导航
5. 调用 Labeler：
   → 多轮 tool loop (最多5轮)
   → 输出 <answer> <reason> [<discovery>]
6. 如果 answer 是临时名称 → 触发 SearchAgent
   → SearchAgent 调查
   → 找到证据 → 写入 EvidenceVault + 更新 answer
7. 写 labeled.txt
8. 更新 ShortMem
9. 记录 token 消耗
```

## 和 opencode-novel-loop 的关键区别

| 方面 | opencode-novel-loop | v5 |
|------|-------------------|----|
| 记忆 | 无 | 证据库（可溯源）+ 简短对话史 |
| 工具分配 | 所有工具给Labeler | Labeler轻量 + SearchAgent重型 |
| 错误隔离 | 天然隔离（无状态） | 通过"Labeler不写内存"隔离 |
| 身份调查 | Labeler自己做 | SearchAgent专门负责 |
| 上限 | ~90%（对话独立限制） | 目标 >92%（有记忆但不污染） |

## 和 novelSpeakerV4 的关键区别

| 方面 | novelSpeakerV4 | v5 |
|------|---------------|----|
| 谁写内存 | Labeler | SearchAgent |
| 证据要求 | 无（Labeler直接写） | 必须有原文行号引用 |
| 置信度 | 无 | verified / candidate 双层 |
| ShortMem | 含reasoning | 只含事实 |
| 状态复杂度 | 高（state_update XML） | 低（Labeler不关心状态） |

# blindroster

本机运行的身份名册推演、发卡规划与发放审计工具。只依赖 Windows + Python 3.12 标准库；所有文件和标准输入输出均使用 UTF-8 JSON。

## 1. 快速开始

在本目录（包含 `blindroster/` 包的目录）打开 PowerShell：

```powershell
# 不公开任何卡
python -m blindroster inspect examples\intro.json

# 试公开两张卡
python -m blindroster inspect examples\intro.json --cards a,b

# 生成最优发卡方案（打印 JSON，同时写入 PLAN.json）
python -m blindroster plan examples\five_batch_tight.json -o PLAN.json

# 复查方案：最优性、可能身份是否齐全、见证名册是否为最小见证
python -m blindroster check examples\five_batch_tight.json PLAN.json
```

运行对拍测试：

```powershell
python -m unittest discover -s tests -v
```

测试中的 oracle 会显式枚举小名单的全部排列笛卡尔积；生产代码不会构造这个笛卡尔积。

## 2. CASE.json 约定

### 2.1 批次和代号

- 2 到 5 批；
- 每批 `2 <= n <= 8` 人；
- 每批内代号为非空 ASCII 字符串且唯一；
- 批次按输入顺序作为“批次先后”；
- 第一批代号就是规范人名。

```json
{
  "batches": [
    {"id": "first",  "codenames": ["A", "B", "C"]},
    {"id": "second", "codenames": ["d", "e", "f"]},
    {"id": "third",  "codenames": ["x", "y", "z"]}
  ]
}
```

也兼容 `{"b1": ["A", "B"]}` 形式的 `batches` 对象，以及 `batch_id/members/names` 等常见字段名。

### 2.2 带批次的引用

证据中的代号必须带批次。推荐写法：

```json
{"batch": "first", "codename": "A"}
```

也接受 `"first:A"`、`["first", "A"]`、`batch_id/name` 等形式。除了把证据对象直接嵌在卡片里，也可以把全部证据放在顶层 `evidence` 中，再让卡片用 `"evidence_ids": ["e4"]` 引用；证据对象也可用 `"card_id"` 标明所属卡片。

### 2.3 证据

基础证据放在 `base_evidence`（也兼容 `evidence`）。证据 ID 必须在基础证据和所有卡片证据之间全局唯一。

```json
[
  {"id": "e1", "type": "same", "a": {"batch": "first", "codename": "A"},
   "b": {"batch": "second", "codename": "d"}},

  {"id": "e2", "type": "different", "a": {"batch": "second", "codename": "d"},
   "b": {"batch": "third", "codename": "x"}},

  {"id": "e3", "type": "quota",
   "x": {"batch": "third", "codenames": ["x", "y"]},
   "y": {"batch": "fourth", "codenames": ["p", "r"]},
   "lo": 2, "hi": 2}
]
```

`quota(X,Y,lo,hi)` 把 `X`、`Y` 分别映射成第一批人名集合，其交集人数必须落在闭区间 `[lo,hi]`。`X/Y` 必须各自只取自一个批次，两批可以不相邻；也可以直接写引用数组：

```json
"x": [{"batch": "b3", "codename": "x"}, {"batch": "b3", "codename": "y"}]
```

### 2.4 资料卡和查询

卡片 ID 在卡片之间唯一；`utility` 必须是正整数；要公开就公开整张卡及其全部证据。

```json
{
  "cards": [
    {
      "id": "a",
      "utility": 10,
      "evidence": [
        {"id": "e4", "type": "different",
         "a": {"batch": "first", "codename": "A"},
         "b": {"batch": "third", "codename": "z"}}
      ]
    }
  ],
  "queries": [
    {
      "id": "qA",
      "source": {"batch": "first", "codename": "A"},
      "target_batch": "third",
      "k": 1
    }
  ]
}
```

输入规模上限为 14 张卡、40 条证据约束、12 条查询；发放部分另有最多 6 方、10 个联盟、联合查询最多 3 人、14 个候选 `(方,卡)` 对。

## 3. inspect 输出和最小见证

`inspect` 对每条查询输出：

- `possible_count`：目标批次中所有可能代号的数量；
- `enough`：`possible_count >= k`；
- `identities[]`：每个可能目标代号一项；
- 每项中的规范人名 `person`；
- `witness`：一份完整名册；
- `witness_key`：该名册的规定字典序键。

见证键按以下方式构造：

1. 按输入中的批次先后；
2. 每批内按代号 ASCII/UTF-8 字节序排序；
3. 读出每个代号对应的第一批人名；
4. 拼成一个长序列；
5. 在支持该目标身份的所有完整名册中取字典序最小者。

因为变量顺序就是该键顺序，求解器按批次顺序尝试字典序排列，并按人名字节序从小到大尝试排列；第一份完整解即为规定的最小见证。

### 矛盾核删除规则

若选定证据后无名册，返回：

```json
{"status": "inconsistent", "conflict_ids": ["e4", "e3", "e2", "e1"]}
```

算法从全部生效证据开始，按 ID 从大到小逐个试删：

- 删掉该 ID 后仍然矛盾：该 ID 不是维持当前矛盾所必需，确认删除；
- 删掉后不再矛盾：恢复该 ID；
- 最后保留下来的 ID 放入 `conflict_ids`（主字段按试删时的降序返回，另给 `conflict_ids_ascending`）。

整数 ID 按数值排序；普通字符串 ID 按文本/字节序，纯数字字符串按数值处理，以避免 `"9"` 和 `"10"` 的自然大小歧义。

## 4. plan 与 check

`plan CASE.json` 枚举最多 \(2^{14}\) 个卡片子集。一个子集可候选，当且仅当：

1. 基础证据 + 所选卡片证据存在合法名册；
2. 所有查询的可能身份数都达到各自的 `k`。

最优顺序严格为：

1. 总效用最大；
2. 卡片数最少；
3. 升序卡片 ID 列表的字典序最小。

没有任何可行集时输出 `"status": "infeasible"`。

`check CASE.json PLAN.json` 会重新求解并检查：

- 所选卡片是否确实为最优，能抓到次优或同效用时错误的平局选择；
- 每个可能目标身份是否有遗漏或多余；
- 每个身份的见证键/完整名册是否等于规定的最小见证；
- PLAN 声称 `infeasible` 时是否其实存在可行方案。

复查报告为 UTF-8 JSON；`ok=true` 时进程退出码为 0，发现问题时为 1，用法/IO/JSON 错误为 2。

## 5. 为什么不会构造批次排列笛卡尔积

每批 `n<=8`，单批全排列最多 `8! = 40320`，求解器只缓存这种**单批**排列，绝不预构造：

\[
(n!)^{\text{批数}-1}
\]

那样的笛卡尔积。实际搜索是逐批连接的回溯 DFS：

1. 第一批固定为规范身份排列。
2. 一次给一整批尝试一个排列，排列按字典序生成。
3. `same/different` 被索引到两个引用所属批次中较晚的批次；当该较晚批次刚被赋值时立即检查。
4. `quota` 的两个集合各属一批；当两批都已赋值时立即计算真实交集人数并检查闭区间。
5. 查询某目标代号是否可能时，只临时加入一条 `same(源引用, 目标引用)` 假设；联合查询则加入整组 `same` 假设，因此检查的是“同一份完整名册”里的完整目标元组，而不是把每个人的可能数相乘。
6. 局部排列若已经违反证据，不可能在后续批次赋值后重新变得合法，因此立即剪枝。
7. 规划可行性对卡片集合单调：增加卡片只会删除名册、不会增加可能身份。因此某个卡片子集不可行时，它的所有超集也不可行，可以整枝剪掉。
8. 发卡 DFS 还用“剩余卡片效用总和”作上界；上界已低于已知最优效用时整枝剪掉。

这些剪枝保持完备：它们只删除已经违反证据的部分解，或被单调性证明不可能恢复匿名阈值的超集。

## 6. release：联盟知识、联合元组和见证

发放输入可以直接是扁平 CASE + 治理字段，也可以把 CASE 放在 `"case"` 中：

```json
{
  "request_id": "req-0001",
  "expected_revision": 0,
  "case": { "...": "同 CASE.json" },
  "parties": ["alpha", "beta"],
  "alliances": [
    {"id": "a1", "members": ["alpha"], "query_id": "qA"},
    {"id": "a2", "members": ["alpha", "beta"], "query_id": "qA"}
  ],
  "joint_query": {
    "id": "joint_AB",
    "sources": [
      {"batch": "first", "codename": "A"},
      {"batch": "first", "codename": "B"}
    ],
    "target_batch": "second",
    "k": 3
  },
  "grants": [
    {"party": "alpha", "card": "not_x"},
    {"party": "beta", "card": "not_y"}
  ]
}
```

规则：

- 最多 6 方、10 个联盟；
- 联盟知识 = 所有成员历史上已见卡的并集；
- 联盟可用 `query_id/query_ids/query/queries` 引用或内联受保护查询；完全不提供查询字段时默认使用 CASE 的全部查询；
- 联合查询最多 3 人，可为每个人分别给 `target_batch`，也可用公共 `target_batch`；
- 阈值按**不同完整目标元组个数**计算；
- 每个联盟都会输出每个合法联合元组及其规范完整见证。

经典两人两批无证据情况中，`(A,B)` 的完整联合目标只有：

```text
(x,y), (y,x)
```

`(x,x)`、`(y,y)` 被同批一一对应排除，所以 `k=3` 一定不达标。见 `examples/joint_threshold3_rejected.json`。

`examples/two_party_exposure.json` 是两家各自达标、但联盟合并线索后只剩一个身份的例子。直接提交会被拒绝且不会产生新发放批次：

```powershell
python -m blindroster release examples\two_party_exposure.json --db ledger.sqlite3
```

### 新发对效用与 release-plan

发卡效用不是按唯一卡号求和，而是按新发的 `(party,card)` 对求和；同一卡号发给两个合作方会形成两个发放在即对。每对默认效用取卡片 `utility`，也可用 `"utility"` 覆盖。已在 `edges` 表中的对永久固定，不再计入新效用。

只规划、不写库：

```powershell
python -m blindroster plan-release REQUEST.json --db ledger.sqlite3
```

若 REQUEST 中给 `candidate_pairs` 并设置 `"select_best": true`（或 `"optimize": true`、`"mode": "plan"`），`release` 会在事务内选择最优新对并提交。平局规则沿用最大效用、最少对数、升序 pair ID 列表字典序最小。

## 7. SQLite 值班交接、幂等和并发

```powershell
# 显式初始化（release 也会自动建表）
python -m blindroster init-db ledger.sqlite3

# 提交一整批发放决议；默认数据库为当前目录 blindroster.sqlite3
python -m blindroster release REQUEST.json --db ledger.sqlite3 --receipt-file receipt.json

# 审计：第 N 批提交后的状态（revision <= N）
python -m blindroster replay ledger.sqlite3 --revision 2

# 严格只使用 revision < N 的事实，即 expected_revision=N 的请求当时看到的状态
python -m blindroster replay ledger.sqlite3 --revision 2 --before
```

SQLite 表：

- `meta`：当前递增 `revision`；
- `batches`：每批的 `request_id`、父版本、请求内容哈希、原始请求、完整回执、CASE 快照和时间；
- `edges`：永久已见边 `(party, card)` 及首次出现批次；
- `revocations`：撤回记录。

提交事务使用 `BEGIN IMMEDIATE`，在同一事务内：

1. 检查 `request_id`：
   - 同 ID 且内容哈希相同：回放到原回执，不新增批次；
   - 同 ID 不同内容：`request_id_conflict`，不新增发放；
2. 检查 `expected_revision == 当前 revision`，旧版本返回 `revision_conflict`；
3. 读取全部历史已见边，合并本次 `grants`；
4. 对所有联盟的单查询和联合查询重新完整验算；
5. 任一联盟不达标则回滚，不新增 revision/edge/batch；
6. 全部通过才插入 edge、batch、回执并把 revision 加一。

因此两个进程若都从旧 revision 0 提交“各自安全、合并后不安全”的两套卡，SQLite 写事务和版本检查保证最多一套成功；另一套得到旧版本冲突。测试 `test_concurrent_same_old_revision_at_most_one_succeeds` 实际启动两个子进程验证。

### 撤回不等于遗忘

如果请求带：

```json
"revocations": [{"party": "alpha", "card": "old_card"}]
```

或全局 `"withdraw_cards": ["old_card"]`，数据库会保留撤回记录，并在 replay 中区分：

- `seen_edges`：历史上看过，永久进入联盟知识；
- `active_edges`：扣除撤回后的当前有效发放；
- `revoked_edges`。

安全验算和见证仍使用 `seen_edges`，因为“昨天发过的卡今天撤回，昨天的观察仍算数”。

### 崩溃注入与重试

测试包含两次真实子进程故障演练：

- 设置 `BLINDROSTER_CRASH=before_commit`：程序在 SQLite `COMMIT` 前用 `os._exit(88)` 硬退出，等价提交前被杀；重启后 revision 仍为旧值，同一请求可重试成功。
- 设置 `BLINDROSTER_CRASH=after_commit_before_receipt`：事务已提交但进程在打印/写回执前以码 89 退出，调用方丢失回执；重启后用相同请求重试，通过幂等检查返回原 revision 和原回执，不会重复发放。

## 8. 回归与对拍测试

`tests/oracle.py` 是仅测试使用的全排列 oracle：固定第一批后，对其余批次的 `itertools.permutations(range(n))` 做完整笛卡尔积，逐条检查证据。

`python -m unittest discover -s tests -v` 覆盖：

- 随机小名单的目标集合与最小见证逐份对拍；
- 矛盾删除后保留的 ID 对拍；
- 随机卡片计划的最优卡片集合对拍；
- `check` 抓次优、漏身份、错见证；
- 两人两批联合元组只有 `(x,y)/(y,x)`，阈值 3 被拒；
- 随机联合查询与全排列联合元组、规范见证对拍；
- 五批紧约束示例；
- 两家单独安全、联盟合并后暴露；
- SQLite 幂等重试、同号异内容、旧版本拒绝、不安全不入库；
- 多次发放后的 replay 联合答案与全排列一致；
- 撤回后历史观察仍参与验算；
- 提交前杀进程、提交后丢回执；
- 两个并发进程从同一旧版本提交时最多一个成功。

## 9. 随附示例

- `examples/intro.json`：A/d 相同、两个排除后只剩 z；卡 `a` 再加“A 不是 z”导致全矛盾。
- `examples/five_batch_tight.json`：五批、每批 3 人、约束较紧的回归案例。
- `examples/five_batch_plan.json`：由 `plan` 生成并经 `check` 验证的方案。
- `examples/joint_threshold3_rejected.json`：两人两批无证据，联合阈值 3 被拒。
- `examples/joint_three_correlated.json`：三个人各自剩两种身份，但同批一一对应使完整联合元组只有 2 个，不能相乘出 8。
- `examples/two_party_exposure.json`：两方各自达标、联盟合并后暴露的发放请求。
- `examples/two_party_already_seen.json`：两份线索均为历史已见边时的 `plan-release` 复盘，单联盟安全、串通联盟不达标。
- `examples/release_safe_demo.json`：可成功提交并 replay 的单方安全发放。

## 10. 非目标和边界

- 名册只在本机计算，不访问网络。
- 不使用第三方库或原生扩展。
- 求解器为精确枚举/回溯，不是概率近似；`n<=8`、批数 <=5 和给定管理上限内可用普通 CPU 运行。
- 若 ID 或 JSON 结构不符合上述约定，CLI 返回 JSON 错误并使用非零退出码，不会静默猜测证据。

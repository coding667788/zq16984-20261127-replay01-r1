# evidencefork

离线数字取证证据集的**形式化复核工具**。给定可信初始镜像、合成写入日志和一批带
时钟世代的只读观测窗口，在允许排除至多 `b` 个完整硬件故障域的前提下，判定证据是否
能被某个自洽的“世界”解释，并对每个证据页在两个全局检查点之间做三分类。

全程使用 Python 3.12 标准库，不依赖任何第三方包，**不遍历整数时间、不枚举写入全序**。

---

## 1. 形式化模型

一个世界（world）由四部分组成，不同世界可以选择不同的全序与时钟偏移：

1. **事务提交全序**：与日志给出的因果边一致，用每对事务的顺序布尔变量编码，
   传递性、反对称、完全性都以子句表达；求解器自己搜索线性化，不预先枚举排列。
2. **整数提交时刻**：每个事务在其有限闭整数区间内取一个时刻，且不同事务提交时刻
   互异（严格先后）。这些是整数差约束（difference logic），由 SPFA 负环检测判定，
   区间端点即使达到 10^9 也只参与常数次松弛。
3. **世代偏移**：每个时钟世代有一个有界整数偏移，同一世代的所有观测共享同一偏移；
   观测的本地窗口经 `全局时刻 = 本地时刻 + 世代偏移` 转换。
4. **读窗口切点**：每个激活观测选择一个提交切点，使得**在同一个瞬间**该窗口报告的
   整组页都能被观察到——禁止把两个事务之间的不同状态拼接成一次读取。

### 关键约束

- 读窗口 `[lo, hi]`（本地）在世代偏移 `g` 下要求存在全局瞬间
  `u ∈ [lo+g, hi+g]`，切点处的页状态逐页等于观测值。
- 同一时刻的观测读到的是该时刻**提交后**的状态（`t_commit <= u` 即可见）。
- 故障域是排除的最小单位：排除一个域会使该域内**所有**来源的观测同时失活，
  预算 `b` 不能用来忽略单个矛盾片段。
- 观测自带摘要（SHA-256）与页序号；摘要不匹配的观测标记为“中毒”，
  其所在故障域必须被排除。

### 求解方法：CDCL(T)

- 布尔部分是自研 CDCL 求解器（`evidencefork/sat.py`）：监视文字单位传播、
  首次 UIP 冲突分析与子句学习、VSIDS、相位保存、Luby 重启、假设查询。
- 理论部分是整数差约束（`evidencefork/difflogic.py`）：约束 `x - y <= w`
  编码为边 `y -> x`（权 `w`），门控边带一个布尔文字起源；SPFA 检测到负环后，
  由环上门控文字的否定构造冲突子句回注 CDCL，实现延迟理论求精（lazy DPLL(T)）。
- 故障域排除用顺序计数器（Sinz 编码）表达“至多 k 个域”，从 k=0 递增求最少排除数。
- 检查点页值用“最后可见写者”令牌编码，保证页状态单调、令牌互斥且穷尽。

---

## 2. 输入 JSON 契约

```jsonc
{
  "initial_image": {
    "pages": [
      {"page": "P1", "value": "0000", "sequence": 0, "digest": "<sha256 hex>"}
    ]
  },
  "write_log": [
    {
      "id": "T1",
      "commit_interval": [10, 20],          // 有限闭整数区间
      "after": [],                            // 因果边：必须先于本事务的事务
      "writes": [
        {"page": "P1", "value": "aaaa", "digest": "<sha256 hex>"}
      ]
    }
  ],
  "generations": [
    {"id": "G1", "offset_interval": [0, 5]}  // 世代唯一偏移的有界区间
  ],
  "fault_domains": ["D1", "D2"],
  "observations": [
    {
      "id": "O1",
      "source": "S1",
      "fault_domain": "D1",
      "generation": "G1",
      "window": [5, 15],                      // 本地闭整数窗口
      "reads": [
        {"page": "P1", "value": "aaaa",
         "sequence": 1, "digest": "<sha256 hex>"}
      ]
    }
  ],
  "checkpoints": [22, 35],                    // 两个全局检查点
  "exclusion_budget": 1                       // 至多排除的故障域数 b
}
```

- `value` 为 hex 字符串（或 0..255 整数数组）；`digest` 是该字节串的
  SHA-256 十六进制摘要，可省略（省略则不校验）。
- 约束上限：最多 18 个写事务、8 个世代；偏移区间端点可达 10^9。

## 3. 输出 JSON 契约

可行时：

```jsonc
{
  "status": "feasible",
  "minimum_excluded_domains": 0,
  "excluded_domains": [],
  "checkpoints": [22, 35],
  "page_classification": [
    {
      "page": "P1",
      "verdict": "possible",   // must_change | must_not_change | possible
      "witness_world": { /* 与该判定一致的一个世界 */ }
    }
  ],
  "witness": { /* 字典序最小的最少排除世界 */ },
  "minimal_unexplainable_observations": []
}
```

- 三分类语义（在**所有**最少排除域数量的世界上量化）：
  - `must_change`：每个这样的世界里，该页在两检查点间都改变；
  - `must_not_change`：每个这样的世界里都不改变；
  - `possible`：既有改变的世界，也有不改变的世界。
- 最小世界的字典序键依次为：排序后的排除域列表、事务 ID 全序序列、
  按世代排序的偏移向量。
- 见证世界给出排除域、事务全序、各世代偏移、提交时刻、每个观测的切点瞬间与
  当时可见事务、以及两个检查点的完整页状态。

无解（预算内无法解释）时：

```jsonc
{
  "status": "infeasible",
  "minimum_excluded_domains": null,
  "minimal_unexplainable_observations": ["O5"],  // 包含关系极小的观测核
  "page_classification": {},
  "witness": null
}
```

该观测核按包含关系极小：初始镜像、写入日志和预算作为固定背景，核内任一观测被
移除后，剩余证据就能在预算内解释；但整个核无法用 `b` 个域排除来消化。

---

## 4. 使用方法

### 命令行

```powershell
# 在仓库根目录 evidencefork/ 下
python -I run_cli.py --input examples/feasible_case.json --output result.json
# 不带 --output 时写到标准输出
python -I run_cli.py -i examples/infeasible_case.json
```

`-I`（隔离模式）保证不会从当前目录加载意外模块；脚本已自行把仓库根加入 `sys.path`。

### 作为库

```python
from evidencefork import solve

with open("problem.json", encoding="utf-8") as fh:
    problem = json.load(fh)
result = solve(problem)
```

### 重新生成合成样例

```powershell
python -I tools/make_examples.py
```

生成 `examples/` 下三个样例：

| 文件 | 场景 |
| --- | --- |
| `feasible_case.json` | 零排除即可解释，覆盖页三分类 |
| `exclusion_case.json` | 必须排除一个故障域才能解释 |
| `infeasible_case.json` | 预算不足，输出包含关系极小观测核 |

---

## 5. 测试

```powershell
python -I -m unittest discover -s tests -v
```

测试套件包含：

- `test_sat.py`：400 组随机 CNF 上 CDCL 与暴力真值表逐例核对，含假设的硬约束语义
  与查询间独立性；
- `test_difflogic.py`：差约束可行/永久负环/门控负环/大区间不枚举；
- `test_bruteforce.py`：小规模实例上**独立枚举**所有因果线性化（全序）、
  故障域排除子集和短偏移区间的每个整数，直接在离散时间上验证读窗口，
  并与 CDCL(T) 的最少排除数、页三分类、极小核逐项核对；
- `test_validation.py`：输入校验、因果环检测、摘要中毒观测与整域排除语义。

## 6. 目录结构

```
evidencefork/
├── evidencefork/
│   ├── __init__.py
│   ├── sat.py          # CDCL 布尔求解器
│   ├── difflogic.py    # 整数差约束（SPFA 负环 + 门控边）
│   ├── model.py        # 问题建模、最少排除、三分类、最小世界、极小核
│   ├── solver.py       # 顶层编排
│   └── cli.py          # JSON 命令行
├── tools/make_examples.py
├── examples/           # 合成样例及其求解结果
├── tests/              # unittest（含暴力交叉验证）
├── run_cli.py          # 根级入口（兼容 python -I）
└── README.md
```

## 7. 从空仓库构建说明

本项目不依赖任何脚手架，全部源码、测试与样例均在本目录从零编写，仅用 Python 3.12
标准库。若环境提供 git，可在本目录执行下列命令建立版本库（当前运行环境未安装
git，故交付物以普通目录形式给出）：

```powershell
git init
git add .
git commit -m "evidencefork: CDCL(T) forensic evidence reconciliation tool"
```

"""evidencefork 核心建模与求解引擎。

世界（world）由四部分组成：
1. 事务提交的一个全序（与因果边一致，不枚举所有排列，用顺序布尔变量编码）；
2. 每个事务的整数提交时刻（有限闭区间、互异，差约束求解，不遍历时间）；
3. 每个时钟世代的唯一整数偏移（有界区间，同世代各观测共享）；
4. 每个读窗口选择一个与整组页观测相容的提交切点（单一切点，禁止拼接）。

故障域排除以布尔门控实现：排除域内观测的所有约束失活；
用顺序计数器编码“至多排除 k 个域”，逐 k 递增求最少排除数。
"""

import hashlib

from .sat import SATSolver, lit, neg, var_of
from .difflogic import DiffLogic


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class InputError(ValueError):
    pass


def _as_hex_bytes(value):
    if isinstance(value, str):
        s = value
        if len(s) % 2:
            raise InputError("hex 字节串长度必须为偶数: %r" % value)
        try:
            return bytes.fromhex(s)
        except ValueError as exc:
            raise InputError("非法 hex 字节串: %r" % value) from exc
    if isinstance(value, list) and all(isinstance(x, int) for x in value):
        if any(not 0 <= x <= 255 for x in value):
            raise InputError("字节数组越界: %r" % value)
        return bytes(value)
    raise InputError("值必须是 hex 字符串或 0..255 的整数数组: %r" % value)


def _require(obj, key, ctx):
    if key not in obj:
        raise InputError("%s 缺少字段 %r" % (ctx, key))
    return obj[key]


def amk_sequential(sat, xs, k):
    """顺序计数器编码“至多 k 个 xs 为真”，返回计数器变量矩阵供恰好约束使用。"""
    n = len(xs)
    if k >= n:
        return None
    # Sinz 顺序计数器：k+1 列，第 k 列仅用于溢出检测
    s = [[sat.new_var() for _ in range(k + 1)] for _ in range(n + 1)]
    # s[0][j] 恒假
    for j in range(k + 1):
        sat.add_clause([neg(lit(s[0][j]))])
    for i in range(n):
        x = xs[i]
        for j in range(k):
            sj = lit(s[i + 1][j])
            sp = lit(s[i][j])
            # ¬s[i][j] -> s[i+1][j]
            sat.add_clause([sp, sj])
            # ¬x_i -> s[i+1][j]
            sat.add_clause([neg(x), sj])
            if j > 0:
                # ¬x_i ∨ ¬s[i][j-1] -> s[i+1][j]
                sat.add_clause([neg(x), neg(lit(s[i][j - 1])), sj])
        # x_i 与 s[i][k-1] 不能同时为真
        sat.add_clause([neg(x), neg(lit(s[i][k]))])
    return s


class ModelEngine:
    def __init__(self, problem: dict, obs_subset=None):
        self.raw = problem
        self._obs_subset = obs_subset
        self._load()
        self._build()

    # ------------------------------------------------------------------ 载入
    def _load(self):
        p = self.raw
        # 初始镜像
        init = _require(p, "initial_image", "问题")
        pages = _require(init, "pages", "initial_image")
        self.initial = {}
        self.initial_seq = {}
        for entry in pages:
            pid = str(_require(entry, "page", "initial_image.pages"))
            val = _as_hex_bytes(_require(entry, "value", "initial_image.pages"))
            self.initial[pid] = val
            if "digest" in entry and entry["digest"].lower() != sha256_hex(val):
                raise InputError("初始镜像页 %s 的摘要不匹配" % pid)
            self.initial_seq[pid] = int(entry.get("sequence", 0))
        self.page_ids = sorted(self.initial)

        # 事务
        log = _require(p, "write_log", "问题")
        self.tx = []
        self.tx_by_id = {}
        for entry in log:
            tid = str(_require(entry, "id", "write_log"))
            if tid in self.tx_by_id:
                raise InputError("事务 ID 重复: %s" % tid)
            lo, hi = _require(entry, "commit_interval", "事务 %s" % tid)
            lo, hi = int(lo), int(hi)
            if lo > hi:
                raise InputError("事务 %s 提交区间为空" % tid)
            writes = {}
            for w in _require(entry, "writes", "事务 %s" % tid):
                pid = str(_require(w, "page", "事务 %s 的写入" % tid))
                if pid not in self.initial:
                    raise InputError("事务 %s 写入未知页 %s" % (tid, pid))
                val = _as_hex_bytes(_require(w, "value", "事务 %s 的写入" % tid))
                writes[pid] = val
                if "digest" in w and w["digest"].lower() != sha256_hex(val):
                    raise InputError("事务 %s 页 %s 的写入摘要不匹配" % (tid, pid))
            rec = {"id": tid, "lo": lo, "hi": hi, "writes": writes}
            self.tx_by_id[tid] = len(self.tx)
            self.tx.append(rec)
        self.n_tx = len(self.tx)
        if self.n_tx > 18:
            raise InputError("写事务数量超过 18 的上限")

        # 因果边
        self.edges = []
        for entry in log:
            tid = str(entry["id"])
            for dep in entry.get("after", []):
                dep = str(dep)
                if dep not in self.tx_by_id:
                    raise InputError("事务 %s 依赖未知事务 %s" % (tid, dep))
                if dep == tid:
                    raise InputError("事务 %s 存在自因果环" % tid)
                self.edges.append((dep, tid))

        # 时钟世代
        gens = _require(p, "generations", "问题")
        self.gens = []
        self.gen_by_id = {}
        for g in gens:
            gid = str(_require(g, "id", "generations"))
            if gid in self.gen_by_id:
                raise InputError("世代 ID 重复: %s" % gid)
            lo, hi = _require(g, "offset_interval", "世代 %s" % gid)
            lo, hi = int(lo), int(hi)
            if lo > hi:
                raise InputError("世代 %s 偏移区间为空" % gid)
            self.gen_by_id[gid] = len(self.gens)
            self.gens.append({"id": gid, "lo": lo, "hi": hi})
        if len(self.gens) > 8:
            raise InputError("世代数量超过 8 的上限")

        # 故障域
        domains = sorted(str(d) for d in _require(p, "fault_domains", "问题"))
        if len(set(domains)) != len(domains):
            raise InputError("故障域 ID 重复")
        self.domains = domains

        # 观测窗口
        obs_list = _require(p, "observations", "问题")
        if self._obs_subset is not None:
            keep = set(self._obs_subset)
            obs_list = [e for idx, e in enumerate(obs_list) if idx in keep]
        self.obs = []
        self.poisoned = set()          # 摘要/序号等硬不一致的观测下标
        for oi, entry in enumerate(obs_list):
            oid = str(_require(entry, "id", "observations"))
            source = str(_require(entry, "source", "观测 %s" % oid))
            domain = str(_require(entry, "fault_domain", "观测 %s" % oid))
            if domain not in self.domains:
                raise InputError("观测 %s 引用未知故障域 %s" % (oid, domain))
            gid = str(_require(entry, "generation", "观测 %s" % oid))
            if gid not in self.gen_by_id:
                raise InputError("观测 %s 引用未知世代 %s" % (oid, gid))
            lo, hi = _require(entry, "window", "观测 %s" % oid)
            lo, hi = int(lo), int(hi)
            if lo > hi:
                raise InputError("观测 %s 窗口为空" % oid)
            reads = {}
            for r in _require(entry, "reads", "观测 %s" % oid):
                pid = str(_require(r, "page", "观测 %s" % oid))
                if pid not in self.initial:
                    raise InputError("观测 %s 读未知页 %s" % (oid, pid))
                val = _as_hex_bytes(_require(r, "value", "观测 %s" % oid))
                reads[pid] = val
                seq = int(r.get("sequence", 0))
                digest_ok = ("digest" not in r) or (
                    r["digest"].lower() == sha256_hex(val))
                if not digest_ok:
                    self.poisoned.add(oi)
                if "sequence" in r and seq < 0:
                    self.poisoned.add(oi)
            rec = {
                "id": oid, "source": source, "domain": domain,
                "gen": gid, "lo": lo, "hi": hi, "reads": reads,
            }
            self.obs.append(rec)
        self.n_obs = len(self.obs)

        self.budget = int(_require(p, "exclusion_budget", "问题"))
        if self.budget < 0:
            raise InputError("排除预算不能为负")

        cps = _require(p, "checkpoints", "问题")
        if len(cps) != 2:
            raise InputError("checkpoints 必须恰好包含两个全局检查点")
        self.cp = [int(cps[0]), int(cps[1])]

        # 因果环检测
        self._check_causal_cycle()

    def _check_causal_cycle(self):
        adj = {i: [] for i in range(self.n_tx)}
        indeg = [0] * self.n_tx
        for a, b in self.edges:
            ia, ib = self.tx_by_id[a], self.tx_by_id[b]
            adj[ia].append(ib)
            indeg[ib] += 1
        queue = [i for i in range(self.n_tx) if indeg[i] == 0]
        seen = 0
        while queue:
            u = queue.pop()
            seen += 1
            for v in adj[u]:
                indeg[v] -= 1
                if indeg[v] == 0:
                    queue.append(v)
        if seen != self.n_tx:
            raise InputError("写事务因果边存在环")

    # ------------------------------------------------------------------ 建模
    def _new_sat(self):
        return SATSolver()

    def _build(self):
        n = self.n_tx
        m = self.n_obs

        # 顺序布尔变量 ord[i][j]：i 在全序中先于 j
        self.ord_var = [[None] * n for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                v = self.sat.new_var()
                self.ord_var[i][j] = v
                self.ord_var[j][i] = v

        # 观测切点可见性变量 vis[o][i]：事务 i 在观测 o 的切点已提交
        self.vis_var = [[self.sat.new_var() for _ in range(n)] for _ in range(m)]

        # 域排除变量
        self.dom_var = {d: self.sat.new_var() for d in self.domains}
        # 观测激活变量（排除域 => 观测失活）
        self.active_var = [self.sat.new_var() for _ in range(m)]
        self._amk_cache = {}          # k -> (xs, s 矩阵)

        # 检查点相关变量惰性构建
        self.cp_built = False

        self._build_order_clauses()
        self._build_domain_clauses()
        self._build_observation_clauses()
        self._build_core_dl_edges()

    def _build_order_clauses(self):
        n = self.n_tx
        sat = self.sat
        # 完全性 + 反对称（每对恰一个方向），由布尔变量天然保证：
        # i<j 用正文字，j<i 用同一变量的负文字
        for i in range(n):
            for j in range(i + 1, n):
                sat.add_clause([self._before(i, j), self._before(j, i)])
        # 传递性：i<j 且 j<k => i<k
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                for k in range(n):
                    if k == i or k == j:
                        continue
                    sat.add_clause([
                        neg(self._before(i, j)),
                        neg(self._before(j, k)),
                        self._before(i, k),
                    ])
        # 因果边
        for a, b in self.edges:
            ia, ib = self.tx_by_id[a], self.tx_by_id[b]
            sat.add_clause([self._before(ia, ib)])

    def _build_domain_clauses(self):
        sat = self.sat
        # 域 <-> 观测激活关系：active_o <=> ¬excluded[domain(o)]
        for o, rec in enumerate(self.obs):
            e = lit(self.dom_var[rec["domain"]])
            a = lit(self.active_var[o])
            sat.add_clause([e, a])              # excluded ∨ active
            sat.add_clause([neg(e), neg(a)])    # ¬excluded ∨ ¬active
        # 中毒观测必须随域一起排除
        for o in self.poisoned:
            sat.add_clause([lit(self.dom_var[self.obs[o]["domain"]])])

    def _amk(self, k):
        if k in self._amk_cache:
            return self._amk_cache[k]
        xs = [lit(self.dom_var[d]) for d in self.domains]
        if k == 0:
            # 至多 0 个：无需计数器，“恰好 0 个”直接用逐域负文字表达
            s = None
        elif k < len(xs):
            s = amk_sequential(self.sat, xs, k)
        else:
            s = None
        self._amk_cache[k] = (xs, s)
        return xs, s

    def _exact_k_literal(self, k):
        """返回要求“恰好 k 个域被排除”的假设文字（基于 AMK(k) 计数器）。"""
        xs, s = self._amk(k)
        if k == 0:
            # 恰好 0 个：每个排除变量都为假（xs 中是排除正文字，需取反）
            return [neg(x) for x in xs]
        if s is None:
            # k == 域总数：所有域排除变量必须为真，逐域返回文字列表
            return list(xs)
        return lit(s[len(xs)][k - 1], True)

    def _build_observation_clauses(self):
        sat = self.sat
        dl = self.dl
        n = self.n_tx
        Z = "Z"
        dl.node(Z)
        for o, rec in enumerate(self.obs):
            active = lit(self.active_var[o])
            # 可见性沿全序单调：若 later 可见且 earlier 先于 later，
            # 则 earlier 必可见。
            # 子句：¬vis[later] ∨ ¬before(earlier, later) ∨ vis[earlier]
            for later in range(n):
                for earlier in range(n):
                    if earlier == later:
                        continue
                    sat.add_clause([
                        neg(active),
                        neg(lit(self.vis_var[o][later])),
                        neg(self._before(earlier, later)),
                        lit(self.vis_var[o][earlier]),
                    ])

            # 页值相容性：切点处每个读页的值必须与观测一致（最后写者模型）
            for pid, observed in rec["reads"].items():
                writers = [i for i in range(n) if pid in self.tx[i]["writes"]]
                # 初始值就是观测值：没有可见的“异值写者”即可
                if self.initial[pid] == observed:
                    for i in writers:
                        if self.tx[i]["writes"][pid] != observed:
                            sat.add_clause([
                                neg(active), neg(lit(self.vis_var[o][i]))])
                    continue
                # 初始值不同：必须存在一个可见且写观测值的事务，
                # 且没有更晚的可见异值写者
                matches = [i for i in writers
                           if self.tx[i]["writes"][pid] == observed]
                if not matches:
                    # 任何世界都无法产生该值 => 观测必须失活
                    sat.add_clause([neg(active)])
                    continue
                options = []
                for i in matches:
                    gate = sat.new_var()
                    options.append(gate)
                    # gate => i 可见
                    sat.add_clause([neg(lit(gate)), lit(self.vis_var[o][i])])
                    # gate 表示 i 是该页最后写者：
                    # 所有“晚于 i”的异值写者必须不可见。
                    # 子句：¬gate ∨ ¬before(i,j) ∨ ¬vis[j]
                    for j in writers:
                        if j == i:
                            continue
                        if self.tx[j]["writes"][pid] == observed:
                            continue
                        sat.add_clause([
                            neg(lit(gate)),
                            neg(self._before(i, j)),
                            neg(lit(self.vis_var[o][j])),
                        ])
                # active => 至少一个匹配写者承担最后写者
                sat.add_clause([neg(active)] + [lit(g) for g in options])

            # 窗口时间差约束（全局时刻 = 本地时刻 + 世代偏移）。
            # active 为真（观测保留）时窗口边激活。
            gidx = self.gen_by_id[rec["gen"]]
            gname = "g%d" % gidx
            uname = "u%d" % o
            dl.node(uname)
            # u - g <= hi
            dl.add_edge(gname, uname, rec["hi"], active)
            # u - g >= lo，即 g - u <= -lo
            dl.add_edge(uname, gname, -rec["lo"], active)
            # vis[o][i] 为真 => t_i <= u，即 t_i - u <= 0：
            # 边 u -> t_i（权 0），vis 为真时激活
            for i in range(n):
                dl.add_edge(uname, "t%d" % i, 0,
                            lit(self.vis_var[o][i]))

    def _build_core_dl_edges(self):
        dl = self.dl
        Z = "Z"
        # 提交区间与互异提交时刻
        for i, rec in enumerate(self.tx):
            t = "t%d" % i
            dl.node(t)
            dl.add_core_edge(Z, t, rec["hi"])        # t_i <= hi
            dl.add_core_edge(t, Z, -rec["lo"])       # t_i >= lo
        for i in range(self.n_tx):
            for j in range(i + 1, self.n_tx):
                # i 先于 j（ord 为真）=> t_i < t_j，即 t_i - t_j <= -1，
                # 边 t_j -> t_i（权 -1），ord 为真时激活；
                # 反向边由负文字门控
                dl.add_edge("t%d" % j, "t%d" % i, -1,
                            lit(self.ord_var[i][j]))
                dl.add_edge("t%d" % i, "t%d" % j, -1,
                            neg(lit(self.ord_var[i][j])))
        # 世代偏移区间
        for g, rec in enumerate(self.gens):
            gname = "g%d" % g
            dl.node(gname)
            dl.add_core_edge(Z, gname, rec["hi"])
            dl.add_core_edge(gname, Z, -rec["lo"])

    # ---------------------------------------------------------- 检查点编码
    def _ensure_checkpoints(self):
        if self.cp_built:
            return
        self.cp_built = True
        sat = self.sat
        dl = self.dl
        n = self.n_tx
        # cpvis[c][i]：事务 i 在检查点 c 之前（含同时刻）已提交
        self.cpvis = [[sat.new_var() for _ in range(n)] for _ in range(2)]
        for c in range(2):
            cpname = "cp%d" % c
            dl.node(cpname)
            dl.add_core_edge("Z", cpname, self.cp[c])
            dl.add_core_edge(cpname, "Z", -self.cp[c])
            for i in range(n):
                # 差约束 x - y <= w 对应边 y -> x（权 w）。
                # cpvis 为真 => t_i <= cp，即 t_i - cp <= 0：
                # 边 cp -> t_i（权 0），cpvis 为真时激活
                dl.add_edge(cpname, "t%d" % i, 0,
                            lit(self.cpvis[c][i]))
                # cpvis 为假 => t_i > cp（即 t_i >= cp+1），
                # 亦即 cp - t_i <= -1：边 t_i -> cp（权 -1），
                # ¬cpvis 为真时激活
                dl.add_edge("t%d" % i, cpname, -1,
                            neg(lit(self.cpvis[c][i])))
            # 与全序一致的单调性：later 可见且 earlier 先于 later
            # => earlier 可见
            for later in range(n):
                for earlier in range(n):
                    if earlier == later:
                        continue
                    sat.add_clause([
                        neg(lit(self.cpvis[c][later])),
                        neg(self._before(earlier, later)),
                        lit(self.cpvis[c][earlier]),
                    ])

        # 每个页在两个检查点的状态令牌（取初始值或某个写者的值，互斥且穷尽）
        # state[(pid,c)] = (tokens, aux)；tokens 含一个初始值令牌 + 每写者一个
        self.state = {}
        for pid in self.page_ids:
            for c in range(2):
                writer_tx = [i for i in range(n)
                             if pid in self.tx[i]["writes"]]
                # 初始值令牌：当且仅当该页所有写者在检查点都不可见
                init_tok = sat.new_var()
                tokens = [init_tok]
                for i in writer_tx:
                    # init_tok => 写者 i 不可见
                    sat.add_clause(
                        [neg(lit(init_tok)), neg(lit(self.cpvis[c][i]))])
                # 所有写者都不可见 => init_tok
                sat.add_clause(
                    [lit(init_tok)] +
                    [lit(self.cpvis[c][i]) for i in writer_tx])

                writer_idx = []
                for i in writer_tx:
                    # wv 表示“i 是该页在该检查点的最后可见写者”
                    wv = sat.new_var()
                    writer_idx.append((i, wv))
                    tokens.append(wv)
                    later = [j for j in writer_tx if j != i]
                    # wv => i 可见
                    sat.add_clause(
                        [neg(lit(wv)), lit(self.cpvis[c][i])])
                    # wv 且 j 晚于 i => j 不可见
                    for j in later:
                        sat.add_clause([
                            neg(lit(wv)),
                            neg(self._before(i, j)),
                            neg(lit(self.cpvis[c][j])),
                        ])
                    # 反向：i 可见，且每个晚于 i 的 j 要么不晚、要么不可见，
                    # 则 i 必为最后可见写者（wv 为真）。
                    # 条件：cpvis[i] 且 对所有 j: ¬before(i,j) ∨ ¬cpvis[j]
                    rev = [neg(lit(self.cpvis[c][i])), lit(wv)]
                    for j in later:
                        rev.append(self._before(i, j))
                        rev.append(lit(self.cpvis[c][j]))
                    sat.add_clause(rev)
                # 令牌互斥
                for a in range(len(tokens)):
                    for b2 in range(a + 1, len(tokens)):
                        sat.add_clause([neg(lit(tokens[a])),
                                        neg(lit(tokens[b2]))])
                # 令牌穷尽
                sat.add_clause([lit(t) for t in tokens])
                self.state[(pid, c)] = (tokens, writer_idx)

        # 每个页的变化令牌：值不同的令牌对
        self.change_tokens = {}
        for pid in self.page_ids:
            t0, w0 = self.state[(pid, 0)]
            t1, w1 = self.state[(pid, 1)]
            vals0 = [self.initial[pid]] + [
                self.tx[i]["writes"][pid] for (i, _w) in w0]
            vals1 = [self.initial[pid]] + [
                self.tx[i]["writes"][pid] for (i, _w) in w1]
            pairs = []
            for a, va in enumerate(vals0):
                for b2, vb in enumerate(vals1):
                    if va != vb:
                        pairs.append((t0[a], t1[b2]))
            self.change_tokens[pid] = pairs

    # --------------------------------------------------------------- 求解
    def _before(self, i, j):
        """返回文字“事务 i 在全序中先于 j”（处理共享变量的方向）。"""
        if i == j:
            raise InputError("事务不能先于自身")
        if i < j:
            return lit(self.ord_var[i][j])
        return neg(lit(self.ord_var[j][i]))
    @property
    def sat(self):
        if not hasattr(self, "_sat"):
            self._sat = self._new_sat()
        return self._sat

    @property
    def dl(self):
        if not hasattr(self, "_dl"):
            self._dl = DiffLogic()
        return self._dl

    def _theory_check(self, assign):
        return self.dl.check(assign)

    def solve(self, extra_assumptions=None):
        return self.sat.solve(
            assumptions=extra_assumptions,
            theory_check=self._theory_check)

    def _forced_excluded_domains(self):
        return sorted({self.obs[o]["domain"] for o in self.poisoned})

    def find_min_exclusion(self):
        """返回 (最少排除数 k, 可行假设列表)；不可行返回 None。"""
        forced = self._forced_excluded_domains()
        base = [lit(self.dom_var[d]) for d in forced]
        if len(forced) > self.budget:
            return None
        for k in range(len(forced), min(self.budget, len(self.domains)) + 1):
            self._amk(k)
            extra = self._exact_k_literal(k)
            extra = extra if isinstance(extra, list) else [extra]
            assumptions = base + extra
            if self.solve(assumptions):
                return k, assumptions
        return None

    # --------------------------------------------------------------- 见证
    def extract_world(self):
        self._ensure_checkpoints()
        assign = self.sat.model()
        values = self.dl.solve_values(assign)

        def is_true(v):
            return assign[v] == 1

        def lit_value(p):
            a = assign[p >> 1]
            if a == -1:
                return -1
            return 1 if (a == 1) == ((p & 1) == 0) else 0

        def before_true(i, j):
            return lit_value(self._before(i, j)) == 1

        order = sorted(
            range(self.n_tx),
            key=lambda i: -sum(1 for j in range(self.n_tx)
                               if i != j and before_true(i, j)),
        )
        # SPFA 的距离是相对超源 Z 的最短路，整体平移不影响可行性；
        # 但偏移与提交时刻有绝对区间，统一减去 dist[Z] 锚定 Z=0。
        shift = values["Z"]

        def gv(name):
            return values[name] - shift

        offsets = {self.gens[g]["id"]: gv("g%d" % g)
                   for g in range(len(self.gens))}
        commits = {self.tx[i]["id"]: gv("t%d" % i)
                   for i in range(self.n_tx)}
        excluded = sorted(d for d in self.domains if is_true(self.dom_var[d]))
        observation_cuts = []
        for o, rec in enumerate(self.obs):
            if not is_true(self.active_var[o]):
                continue
            visible = [self.tx[i]["id"]
                       for i in range(self.n_tx) if is_true(self.vis_var[o][i])]
            observation_cuts.append({
                "observation": rec["id"],
                "instant_global": gv("u%d" % o),
                "visible_committed_tx": visible,
            })
        cp_states = []
        for c in range(2):
            pages = {}
            for pid in self.page_ids:
                tokens, writer_idx = self.state[(pid, c)]
                true_toks = [t for t in tokens if is_true(t)]
                if true_toks:
                    tok = true_toks[0]
                else:
                    # 令牌未决：穷尽约束保证至少一个可取，
                    # 选第一个未被否定的令牌（初始令牌优先）
                    tok = next(t for t in tokens
                               if assign[t] == -1)
                tok_to_tx = {wv: i for (i, wv) in writer_idx}
                if tok == tokens[0]:
                    val = self.initial[pid]
                else:
                    i = tok_to_tx[tok]
                    val = self.tx[i]["writes"][pid]
                pages[pid] = val.hex()
            cp_states.append({"checkpoint": self.cp[c], "pages": pages})
        return {
            "excluded_domains": excluded,
            "transaction_order": [self.tx[i]["id"] for i in order],
            "generation_offsets": [
                {"generation": gid, "offset": offsets[gid]}
                for gid in sorted(offsets,
                                  key=lambda x: self.gen_by_id[x])],
            "commit_times": commits,
            "observation_cuts": observation_cuts,
            "checkpoint_states": cp_states,
        }

    # ----------------------------------------------------------- 页分类
    def classify_pages(self, k, base_assumptions):
        self._ensure_checkpoints()
        result = {}
        witness_worlds = {}
        for pid in self.page_ids:
            can_change = False
            can_stay = False
            stay_witness = None
            change_witness = None
            t0, _ = self.state[(pid, 0)]
            t1, _ = self.state[(pid, 1)]
            vals0 = self._state_values(pid, 0)
            vals1 = self._state_values(pid, 1)
            # 同值可达？成功时立即固化见证，避免后续查询污染模型
            for a, va in enumerate(vals0):
                if can_stay:
                    break
                for b2, vb in enumerate(vals1):
                    if va != vb:
                        continue
                    if self.solve(base_assumptions +
                                  [lit(t0[a]), lit(t1[b2])]):
                        can_stay = True
                        stay_witness = self.extract_world()
                        break
            # 异值可达？
            for a, va in enumerate(vals0):
                if can_change:
                    break
                for b2, vb in enumerate(vals1):
                    if va == vb:
                        continue
                    if self.solve(base_assumptions +
                                  [lit(t0[a]), lit(t1[b2])]):
                        can_change = True
                        change_witness = self.extract_world()
                        break
            if can_change and can_stay:
                label = "possible"
            elif can_change:
                label = "must_change"
            else:
                label = "must_not_change"
            result[pid] = label
            # 给出与判定一致的见证：必变取异值见证，否则取同值见证
            witness_worlds[pid] = (
                change_witness if can_change else stay_witness)
        return result, witness_worlds

    def _state_values(self, pid, c):
        tokens, writer_idx = self.state[(pid, c)]
        vals = [self.initial[pid]]
        for i, _wv in writer_idx:
            vals.append(self.tx[i]["writes"][pid])
        return vals

    # ----------------------------------------------------- 最小见证世界
    def minimize_world(self, k, base_assumptions):
        """在最少排除域世界中按 (排除域列表, 事务ID序列, 世代偏移向量)
        的字典序求最小世界。每一步都以 SAT 可达性为前提。"""
        self._ensure_checkpoints()
        sat = self.sat

        # 1) 排除域列表最小：逐域固定不排除（可行则保持）。
        #    基数假设中已出现的文字不重复添加，避免同文字极性冲突。
        base_set = set(base_assumptions)
        assumptions = list(base_assumptions)
        # 记录最小化确定的具体排除域决策（供分类在所有最少排除世界上使用，
        # 但不携带下面才固定的全序/偏移约束）
        domain_assumptions = list(base_assumptions)
        for d in self.domains:
            stay = neg(lit(self.dom_var[d]))
            go = lit(self.dom_var[d])
            if stay in base_set or go in base_set:
                continue
            trial = assumptions + [stay]
            if self.solve(trial):
                # 可以不排除该域：固定为保留
                assumptions = trial
                domain_assumptions = trial
            else:
                # 必须排除该域：显式固定排除极性
                assumptions = assumptions + [go]
                domain_assumptions = domain_assumptions + [go]
        assert self.solve(assumptions)

        # 2) 事务 ID 序列最小：按位置贪心选择最小可用事务
        n = self.n_tx
        remaining = set(range(n))
        prefix = []
        while remaining:
            for i in sorted(remaining, key=lambda x: self.tx[x]["id"]):
                cons = [self._before(i, j)
                        for j in remaining if j != i]
                if self.solve(assumptions + cons):
                    prefix.append(i)
                    assumptions += cons
                    remaining.remove(i)
                    break
            else:  # pragma: no cover - 理论上不可达
                raise RuntimeError("最小全序构造失败")

        # 3) 世代偏移向量最小：按世代排序逐分量二分最小化
        z_idx = self.dl.index["Z"]
        for g in range(len(self.gens)):
            gname = "g%d" % g
            lo, hi = self.gens[g]["lo"], self.gens[g]["hi"]
            g_idx = self.dl.index[gname]
            # 可原地收紧的上界边：g_g <= mid（核心边已保留下界）
            edge_idx = len(self.dl.edges)
            self.dl.edges.append((z_idx, g_idx, hi, None))
            # 初始上界本身必须可行，作为不变式
            assert self.solve(assumptions)
            while lo < hi:
                mid = (lo + hi) // 2
                self.dl.edges[edge_idx] = (z_idx, g_idx, mid, None)
                if self.solve(assumptions):
                    hi = mid
                else:
                    # 恢复当前可行上界，保证下一次判定前提一致
                    self.dl.edges[edge_idx] = (z_idx, g_idx, hi, None)
                    lo = mid + 1
            self.dl.edges[edge_idx] = (z_idx, g_idx, lo, None)
            assert self.solve(assumptions)
        # 返回最小世界、完整固定假设，以及只含排除域决策的假设
        # （分类用后者：覆盖所有最少排除世界，不绑定具体全序/偏移）
        return self.extract_world(), assumptions, domain_assumptions

    # --------------------------------------------- 无解时的极小观测核
    def minimal_bad_observations(self):
        """预算 b 内不可解释时，返回包含关系极小的观测 ID 列表。"""
        forced = self._forced_excluded_domains()
        if len(forced) > self.budget:
            # 中毒观测本身构成极小核
            return sorted(self.obs[o]["id"] for o in self.poisoned)

        # 从全部观测开始逐个尝试删除；每次用独立引擎判定，保持极小性
        current = list(range(self.n_obs))
        for candidate in list(current):
            trial = [o for o in current if o != candidate]
            if not self._subset_feasible(trial):
                current = trial
        return sorted(self.obs[o]["id"] for o in current)

    def _subset_feasible(self, obs_subset):
        """仅保留给定观测、预算 b 个域时是否存在一致世界。"""
        sub = ModelEngine(self.raw, obs_subset=obs_subset)
        forced = sub._forced_excluded_domains()
        if len(forced) > self.budget:
            return False
        base = [lit(sub.dom_var[d]) for d in forced]
        for k in range(len(forced),
                       min(self.budget, len(sub.domains)) + 1):
            sub._amk(k)
            extra = sub._exact_k_literal(k)
            extra = extra if isinstance(extra, list) else [extra]
            if sub.solve(base + extra):
                return True
        return False

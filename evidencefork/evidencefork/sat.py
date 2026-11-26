"""最小 CDCL SAT 求解器（纯标准库）。

文字编码：变量 v 的正文字为 2*v，负文字为 2*v+1。
- neg(lit) = lit ^ 1
- var(lit) = lit >> 1
- 赋值取值：-1 未赋值，0=False，1=True

支持：
- 监视文字（watched literals）单位传播
- 首次 UIP 冲突分析与子句学习
- VSIDS 变量活性、相位保存、Luby 重启
- 假设（assumptions）以及外部理论回调（延迟理论检查，返回冲突子句）
"""

from collections import deque


def lit(var, positive=True):
    return var * 2 + (0 if positive else 1)


def neg(p):
    return p ^ 1


def var_of(p):
    return p >> 1


class SATSolver:
    def __init__(self):
        self.n_vars = 0
        # 子句库：每个子句是文字列表；学习子句与原始子句统一存放
        self.clauses = []
        self.watches = {}          # 文字 -> 监视该文字的子句下标列表
        self.assign = []           # -1/0/1
        self.level = []
        self.reason = []           # 变量的蕴涵理由子句下标，决策为 None
        self.activity = []
        self.polarity = []         # 相位保存：1 偏好负文字，0 偏好正文字
        self.trail = []
        self.trail_lim = []        # 每个决策层在 trail 中的起点
        self.qhead = 0
        self.var_inc = 1.0
        self.var_decay = 0.95
        self.unsat = False
        self.conflict_assumptions = []

    # ---------- 变量与子句 ----------
    def new_var(self):
        v = self.n_vars
        self.n_vars += 1
        self.assign.append(-1)
        self.level.append(-1)
        self.reason.append(None)
        self.activity.append(0.0)
        self.polarity.append(0)
        return v

    def add_clause(self, lits):
        lits = list(dict.fromkeys(lits))          # 去重
        if any(neg(p) in lits for p in lits):
            return                                # 重言式，丢弃
        if not lits:
            self.unsat = True
            return
        cr = len(self.clauses)
        self.clauses.append(lits)
        if len(lits) == 1:
            return                                  # 单位子句在 solve 时入队
        self.watches.setdefault(lits[0], []).append(cr)
        self.watches.setdefault(lits[1], []).append(cr)

    # ---------- 赋值基本操作 ----------
    def decision_level(self):
        return len(self.trail_lim)

    def value(self, p):
        a = self.assign[var_of(p)]
        if a == -1:
            return -1
        want_pos = (p & 1) == 0
        return 1 if (a == 1) == want_pos else 0

    def enqueue(self, p, reason_cr=None):
        v = var_of(p)
        if self.assign[v] != -1:
            return
        self.assign[v] = 1 if (p & 1) == 0 else 0
        self.level[v] = self.decision_level()
        self.reason[v] = reason_cr
        self.trail.append(p)

    def _drop_temp_clauses(self, temp):
        """移除本次求解的假设单位子句（位于子句库末尾）。

        单位子句不建监视，但删除会改变其后子句下标，因此：
        清空所有理由、回退全部赋值并重建监视下标映射。
        """
        if not temp:
            return
        temp_set = set(temp)
        for v in range(self.n_vars):
            self.reason[v] = None
            self.assign[v] = -1
            self.level[v] = -1
        self.trail = []
        self.trail_lim = []
        self.qhead = 0
        for cr in sorted(temp, reverse=True):
            del self.clauses[cr]
        # 重建监视列表（剔除已删子句，下标对齐新 clauses）
        new_watches = {}
        for cr, lits in enumerate(self.clauses):
            if len(lits) < 2:
                continue
            for p in (lits[0], lits[1]):
                new_watches.setdefault(p, []).append(cr)
        self.watches = new_watches

    def cancel_until(self, lvl):
        if self.decision_level() <= lvl:
            return
        cut = self.trail_lim[lvl]
        for p in self.trail[cut:]:
            v = var_of(p)
            self.polarity[v] = p & 1
            self.assign[v] = -1
            self.reason[v] = None
        del self.trail[cut:]
        del self.trail_lim[lvl:]
        self.qhead = len(self.trail)

    def bump_var(self, v):
        self.activity[v] += self.var_inc
        if self.activity[v] > 1e100:
            self.activity = [a * 1e-100 for a in self.activity]
            self.var_inc *= 1e-100
        self.var_inc /= self.var_decay

    # ---------- 单位传播 ----------
    def propagate(self):
        while self.qhead < len(self.trail):
            p = self.trail[self.qhead]
            self.qhead += 1
            f = neg(p)                              # 变为假的文字
            old = self.watches.get(f)
            if not old:
                continue
            keep = []
            conflict_cr = None
            for idx, cr in enumerate(old):
                lits = self.clauses[cr]
                # 保证假文字位于 index 1
                if lits[0] == f:
                    lits[0], lits[1] = lits[1], lits[0]
                first = lits[0]
                vf = self.value(first)
                if vf == 1:
                    keep.append(cr)
                    continue
                new_watch = None
                for k in range(2, len(lits)):
                    if self.value(lits[k]) != 0:    # 非假即可接手监视
                        new_watch = k
                        break
                if new_watch is not None:
                    lits[1], lits[new_watch] = lits[new_watch], lits[1]
                    self.watches.setdefault(lits[1], []).append(cr)
                else:
                    keep.append(cr)                 # 仍由 f 监视
                    if vf == -1:
                        self.enqueue(first, cr)     # 单位传播
                    else:
                        conflict_cr = cr
                        keep.extend(old[idx + 1:])  # 剩余监视者不能丢失
                        break
            self.watches[f] = keep
            if conflict_cr is not None:
                return conflict_cr
        return None

    # ---------- 冲突分析（首次 UIP） ----------
    def analyze(self, confl_cr):
        seen = [False] * self.n_vars
        learnt = []
        path_count = 0
        p = -1
        reason_cr = confl_cr
        i = len(self.trail) - 1
        cur_level = self.decision_level()
        while True:
            if reason_cr is not None:
                for q in self.clauses[reason_cr]:
                    if q == p:
                        continue
                    v = var_of(q)
                    if seen[v] or self.level[v] == 0:
                        continue
                    seen[v] = True
                    self.bump_var(v)
                    if self.level[v] == cur_level:
                        path_count += 1
                    else:
                        learnt.append(q)
            while i >= 0 and not seen[var_of(self.trail[i])]:
                i -= 1
            if i < 0:
                break
            p = self.trail[i]
            v = var_of(p)
            seen[v] = False
            path_count -= 1
            i -= 1
            if path_count == 0:
                break
            reason_cr = self.reason[v]
        asserting = neg(p)
        learnt.append(asserting)
        if len(learnt) == 1:
            bt_level = 0
        else:
            bt_level = max(self.level[var_of(q)] for q in learnt[:-1])
        return learnt, bt_level, asserting

    # ---------- 决策 ----------
    def pick_branch_var(self):
        best = -1
        best_act = -1.0
        for v in range(self.n_vars):
            if self.assign[v] == -1 and self.activity[v] > best_act:
                best_act = self.activity[v]
                best = v
        return best

    # ---------- Luby 重启序列 ----------
    @staticmethod
    def luby(i):
        size = 1
        seq = 1
        while size < i + 1:
            seq += 1
            size = 2 * seq - 1
        while size - 1 != i:
            size = (size - 1) // 2
            seq -= 1
            if i >= size:
                return 1 << (seq - 1)
        return 1 << (seq - 1)

    def solve(self, assumptions=None, theory_check=None, restart_unit=100):
        """返回 True/False。theory_check(assign) 返回 None 或冲突子句（文字列表）。

        假设以临时单位子句形式加入，作为第 0 层硬约束，
        理论学习只能在假设之内求解而无法翻转假设；求解结束移除临时子句。
        """
        if self.unsat:
            return False
        assumptions = list(assumptions or [])
        # 加入假设单位子句（去重已有的单位子句）
        existing_units = {c[0] for c in self.clauses if len(c) == 1}
        temp = []
        for a in assumptions:
            if a in existing_units or neg(a) in existing_units:
                continue
            temp.append(len(self.clauses))
            self.clauses.append([a])
        self.trail = []
        self.trail_lim = []
        self.qhead = 0
        # 重置赋值（学习子句保留）
        for v in range(self.n_vars):
            self.assign[v] = -1
            self.reason[v] = None
            self.level[v] = -1

        # 单位子句在第 0 层入队。临时假设单位的理由记为 None，
        # 避免子句删除后 reason 悬空；永久单位子句保留理由下标。
        temp_set = set(temp)
        unit_conflict = False
        for cr, lits in enumerate(self.clauses):
            if len(lits) == 1:
                p = lits[0]
                if self.value(p) == 0:
                    unit_conflict = True
                    break
                if self.value(p) == -1:
                    self.enqueue(p, None if cr in temp_set else cr)
        if unit_conflict or self.propagate() is not None:
            # 可能是假设组合冲突，不永久标记；学习子句已记录矛盾
            self._drop_temp_clauses(temp)
            return False

        base_level = self.decision_level()   # 恒为 0

        n_conflicts = 0
        restart_index = 1
        restart_limit = restart_unit * self.luby(restart_index)
        while True:
            confl = self.propagate()
            if confl is not None:
                if self.decision_level() == base_level:
                    # 与第 0 层（含假设单位子句）冲突：该假设组合不可满足
                    self._drop_temp_clauses(temp)
                    return False
                n_conflicts += 1
                learnt, bt, asserting = self.analyze(confl)
                self.cancel_until(max(bt, base_level))
                self.add_clause(learnt)
                self.enqueue(asserting, len(self.clauses) - 1)
                if n_conflicts >= restart_limit:
                    restart_index += 1
                    restart_limit = restart_unit * self.luby(restart_index)
                    # 假设已是第 0 层单位，重启只需回退所有决策
                    self.cancel_until(base_level)
                continue

            # 布尔传播到达不动点：延迟理论检查
            if theory_check is not None:
                nogood = theory_check(self.assign)
                if nogood is not None:
                    if not nogood:
                        # 永久负环（无门控可关闭）：任何赋值都不可行
                        self._drop_temp_clauses(temp)
                        return False
                    n_conflicts += 1
                    cr = len(self.clauses)
                    self.add_clause(nogood)
                    if self.decision_level() == base_level:
                        # 第 0 层理论冲突：显式检查新子句是否已与单位假设
                        # 矛盾（监视机制不会重放已有的第 0 层赋值）
                        if all(self.value(q) == 0 for q in nogood):
                            self._drop_temp_clauses(temp)
                            return False
                        if self.propagate() is not None:
                            self._drop_temp_clauses(temp)
                            return False
                        continue
                    # 高决策层冲突：UIP 分析后回退断言
                    learnt, bt, asserting = self.analyze(cr)
                    self.cancel_until(max(bt, base_level))
                    self.add_clause(learnt)
                    if self.value(asserting) == 0:
                        self._drop_temp_clauses(temp)
                        return False
                    if self.value(asserting) == -1:
                        self.enqueue(asserting, len(self.clauses) - 1)
                    continue

            v = self.pick_branch_var()
            if v == -1:
                # 完整模型：保留赋值快照后清理临时假设子句
                model_snapshot = list(self.assign)
                self._drop_temp_clauses(temp)
                self._last_model = model_snapshot
                return True
            self.trail_lim.append(len(self.trail))
            self.enqueue(lit(v, positive=(self.polarity[v] == 0)))

    def model(self):
        return getattr(self, "_last_model", list(self.assign))

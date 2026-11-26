"""整数差约束理论：x - y <= c 的可行性与赋值提取。

约束图中的每条边 y -> x（权 c）表示 x - y <= c。
可行性通过 SPFA 检测负环（负环等价于差约束不可行），
不遍历整数时间，区间端点再大也只参与常数次松弛。
门控边带一个布尔文字作为起源：理论检查时该文字为假的边被跳过；
检测到负环后，由环上的门控起源生成冲突子句（nogood）。
"""

from collections import deque


class DiffLogic:
    def __init__(self):
        self.nodes = []
        self.index = {}
        self.edges = []          # (u, v, w, origin_lit | None)

    def node(self, name):
        if name not in self.index:
            self.index[name] = len(self.nodes)
            self.nodes.append(name)
        return self.index[name]

    def add_edge(self, u_name, v_name, w, origin=None):
        u = self.node(u_name)
        v = self.node(v_name)
        self.edges.append((u, v, w, origin))

    # 永久边：任何世界都必须满足
    def add_core_edge(self, u_name, v_name, w):
        self.add_edge(u_name, v_name, w, None)

    @staticmethod
    def _literal_false(origin, assign):
        """边在门控文字为真时激活；未决时先不激活（等定夺后再检查）。"""
        if origin is None:
            return False
        v = origin >> 1
        a = assign[v]
        if a == -1:
            return True
        pos = (origin & 1) == 0
        return (a == 1) != pos

    def check(self, assign, trace_cycle=False):
        """返回 None（可行）或负环上的门控起源列表（空列表表示永久矛盾）。"""
        n = len(self.nodes)
        dist = [0] * n
        in_queue = [True] * n
        count = [0] * n
        prev = [-1] * n
        queue = deque(range(n))
        active = [
            (u, v, w, o) for (u, v, w, o) in self.edges
            if not self._literal_false(o, assign)
        ]
        adj = [[] for _ in range(n)]
        for ei, (u, v, w, o) in enumerate(active):
            adj[u].append((v, w, ei))

        while queue:
            u = queue.popleft()
            in_queue[u] = False
            du = dist[u]
            for (v, w, ei) in adj[u]:
                nd = du + w
                if nd < dist[v]:
                    dist[v] = nd
                    prev[v] = ei
                    if not in_queue[v]:
                        count[v] += 1
                        if count[v] >= n:
                            cyc = self._extract_cycle(v, active, prev, assign)
                            if trace_cycle:
                                return cyc, self._cycle_names(v, active, prev)
                            return cyc
                        # SLF 优化
                        if queue and nd < dist[queue[0]]:
                            queue.appendleft(v)
                        else:
                            queue.append(v)
                        in_queue[v] = True
        return None

    def _cycle_names(self, start, active, prev):
        n = len(prev)
        seen = [False] * n
        x = start
        while not seen[x]:
            seen[x] = True
            x = active[prev[x]][0]
        names = []
        y = x
        while True:
            ei = prev[y]
            u, v, w, o = active[ei]
            names.append((self.nodes[u], self.nodes[v], w))
            y = u
            if y == x:
                break
        return names

    @staticmethod
    def _extract_cycle(start, active, prev, assign):
        n = len(prev)
        seen = [False] * n
        x = start
        while not seen[x]:
            seen[x] = True
            ei = prev[x]
            if ei < 0:
                return []
            x = active[ei][0]
        # x 位于负环上，沿 prev 走一圈收集门控起源
        origins = []
        y = x
        while True:
            ei = prev[y]
            o = active[ei][3]
            if o is not None and o not in origins:
                origins.append(o)
            y = active[ei][0]
            if y == x:
                break
        # 冲突子句：环上每条门控边的门控必须有一个为假。
        # 已为真的门控取反；未决门控直接取反（强制为假以打断该环）。
        nogood = []
        for o in origins:
            v = o >> 1
            a = assign[v]
            if a == -1 or ((a == 1) == ((o & 1) == 0)):
                nogood.append(o ^ 1)
        return nogood

    def solve_values(self, assign=None):
        """可行时返回节点名 -> 整数赋值（超源最短路）。

        给定布尔赋值时跳过门控为假的边。
        """
        n = len(self.nodes)
        dist = [0] * n
        in_queue = [True] * n
        count = [0] * n
        queue = deque(range(n))
        adj = [[] for _ in range(n)]
        for (u, v, w, o) in self.edges:
            if self._literal_false(o, assign):
                continue
            adj[u].append((v, w))
        while queue:
            u = queue.popleft()
            in_queue[u] = False
            for (v, w) in adj[u]:
                nd = dist[u] + w
                if nd < dist[v]:
                    dist[v] = nd
                    if not in_queue[v]:
                        count[v] += 1
                        if count[v] >= n:
                            raise RuntimeError("差约束图存在负环，无法提取赋值")
                        queue.append(v)
                        in_queue[v] = True
        return {self.nodes[i]: dist[i] for i in range(n)}

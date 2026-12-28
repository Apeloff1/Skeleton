"""Shortest paths for unweighted, directed room and tile graphs."""
from collections import deque
from typing import Dict, List


class Pathfinder:
    def path(self, start: int, goal: int, graph: Dict[int, List[int]]) -> List[int]:
        """Break ties by neighbour order. Unreachable destinations have no path."""
        parent = {start: start}
        pending = deque([start])
        while pending:
            node = pending.popleft()
            if node == goal:
                result = [node]
                while node != start:
                    node = parent[node]
                    result.append(node)
                return result[::-1]
            for other in graph.get(node, ()):
                if other not in parent:
                    parent[other] = node
                    pending.append(other)
        return []

import logging
from collections import deque

from src.core.cache import cache_get, cache_set
from src.database.crud.nodes import get_graph_by_scan_id, merge_subgraph

SUBGRAPH_TTL = 60 * 60 * 24

NODE_PROPS = {
    "name",
    "ecosystem",
    "version",
    "contributors_count",
    "last_commit_at",
    "is_archived",
    "github_repo_url",
    "stars",
    "open_issues_count",
    "bus_factor",
}

logger = logging.getLogger(__name__)


def _memo_key(name: str, version: str) -> str:
    """
    Форма ключа для работы с подграфами в redis.
    """
    return f"graph:pypi:{name}:{version}"


async def get_cached_subgraph(name: str, version: str) -> dict | None:
    """
    Ищет в кеше существующий подграф.
    """
    return await cache_get(_memo_key(name, version))


async def set_cached_subgraph(
    name: str,
    version: str,
    nodes: list[dict],
    edges: list[dict],
):
    """
    Сохраняет JSON с TTL. Ошибки Redis логируются как warning.
    """
    payload = {"nodes": nodes, "edges": edges}
    await cache_set(_memo_key(name, version), payload, SUBGRAPH_TTL)


async def copy_subgraph_to_scan(scan_id: int, subgraph: dict) -> int:
    """
    Копирует подграф в Neo4j с новым scan_id.
    """
    nodes = subgraph.get("nodes", [])
    if not nodes:
        return 0

    edges = subgraph.get("edges", [])

    # Очистка узлов от лишних полей и упаковка свойств в словарь props для Neo4j
    prepared_nodes = [
        {
            "name": node["name"],
            "ecosystem": node["ecosystem"],
            # фильтр None чтобы не затирать существующие поля
            "props": {prop: node[prop] for prop in NODE_PROPS if node.get(prop) is not None},
        }
        for node in nodes
    ]

    # Дублирование подграфа с новым scan_id
    await merge_subgraph(scan_id, prepared_nodes, edges)

    logger.info("Memo HIT: copied %d nodes, %d edges", len(nodes), len(edges))
    return len(nodes)


def _clean_nodes(raw_nodes: list[dict]) -> list[dict]:
    """
    Очищает свойства узлов из БД под необходимые NODE_PROPS.
    Нужно для кеширования в Redis только необходимых свойств.
    """
    cleaned_nodes = []

    for node in raw_nodes:
        clean_node = {}
        for key, value in node.items():
            if key in NODE_PROPS and value is not None:
                clean_node[key] = value
        cleaned_nodes.append(clean_node)

    return cleaned_nodes


def _build_children_map(edges: list[dict]) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """
    Проходит по всем рёбрам графа и для каждого родительского пакета собирает
    список пакетов, которые зависят от него напрямую (глубина 1 шаг, без рекурсии
    вглубь графа).
    Возвращает словарь сопоставления родителя и списка его ПРЯМЫХ потомков:
    {(parent_name, parent_ecosystem): [(child_name, child_ecosystem), ...]}.
    Используется для оптимизации поиска по пакетам в _find_branch_packages.
    """
    children_map = {}

    for edge in edges:
        parent = (edge["parent_name"], edge["parent_ecosystem"])
        child = (edge["child_name"], edge["child_ecosystem"])

        if parent not in children_map:
            children_map[parent] = []
        children_map[parent].append(child)

    return children_map


def _find_branch_packages(
    start_package: tuple[str, str],
    children_map: dict[tuple[str, str], list[tuple[str, str]]],
) -> set[tuple[str, str]]:
    """
    Собирает список для одного пакета: возвращает сам пакет
    и все зависимости, которые тянутся от него до самого низа.

    Использует классический обход в ширину (BFS):
    - queue (очередь deque): кого ещё нужно проверить (идём этаж за этажом).
    - visited_packages (множество set): кого уже проверили (защита от повторной проверки).
    """
    visited_packages = set()  # какие пакеты уже обошли
    queue = deque([start_package])  # ставим в очередь первый пакет для анализа

    while queue:
        # Вычёркиваем первый пакет из очереди и делаем его текущим
        current_package = queue.popleft()
        visited_packages.add(current_package)

        # Берём из карты всех прямых детей текущего пакета
        children = children_map.get(current_package, [])
        for child in children:
            # Если ребёнка ещё нет в списке проверенных — ставим в конец очереди
            if child not in visited_packages:
                queue.append(child)

    return visited_packages


async def cache_all_subgraphs(scan_id: int) -> None:
    """
    Берёт граф скана из Neo4j и нарезает его на подграфы — по одному на каждый пакет.
    Каждый подграф сохраняет в Redis под своим ключом.
    """
    # получение узлов и связей из БД в сыром виде
    raw_nodes, all_edges = await get_graph_by_scan_id(scan_id)
    if not raw_nodes:
        return

    clean_nodes = _clean_nodes(raw_nodes)  # очистка узлов от лишних данных
    children_map = _build_children_map(all_edges)  # построение карты прямых зависимостей

    # упаковка "чистых" узлов в словарь по имени, чтобы быстро доставать
    nodes_by_key = {(node["name"], node["ecosystem"]): node for node in clean_nodes}

    # по очереди берет каждый "очищенный" узел и нарезает под него личный граф
    for pkg_key, root_node in nodes_by_key.items():
        # имена всех узлов, которые тянутся вниз от текущего
        branch_keys = _find_branch_packages(pkg_key, children_map)

        # сборка узлов с данными для текущей ветки
        sub_nodes = []
        for key in branch_keys:
            if key in nodes_by_key:
                sub_nodes.append(nodes_by_key[key])

        # сборка связей, которые лежат в текущей ветке
        sub_edges = []
        for edge in all_edges:
            parent = (edge["parent_name"], edge["parent_ecosystem"])
            child = (edge["child_name"], edge["child_ecosystem"])

            if parent in branch_keys and child in branch_keys:
                sub_edges.append(edge)

        # сохранение нарезанного подграфа
        await set_cached_subgraph(
            name=root_node["name"],
            version=root_node["version"],
            nodes=sub_nodes,
            edges=sub_edges,
        )

from neomodel import adb

from src.database.graph_models import PackageNode, ScanNode


async def create_scan_node(
    scan_id: int,
    root_package: str,
    status: str,
) -> ScanNode:
    """
    Найти или создать скан. При повторном вызове — обновить.
    """
    node = await ScanNode.nodes.get_or_none(scan_id=scan_id)
    if node is None:
        node = ScanNode(
            scan_id=scan_id,
            root_package=root_package,
            status=status,
        )
    else:
        node.root_package = root_package  # type: ignore[reportAttributeAccessIssue]
        node.status = status  # type: ignore[reportAttributeAccessIssue]

    await node.save()
    return node


async def get_scan_node(scan_id: int) -> ScanNode | None:
    """
    Возвращает узел Scan или None.
    """
    return await ScanNode.nodes.get_or_none(scan_id=scan_id)


async def update_scan_node_status(scan_id: int, status: str) -> bool:
    """
    Меняет статус скана на указанный.
    """
    scan_node = await ScanNode.nodes.get_or_none(scan_id=scan_id)
    if scan_node is None:
        return False
    scan_node.status = status  # type: ignore[reportAttributeAccessIssue]
    await scan_node.save()
    return True


async def create_package_node(
    scan_id: int,
    name: str,
    ecosystem: str,
    **fields,
) -> PackageNode:
    """Найти пакет по (scan_id, name, ecosystem). Если нет — создать. Если есть — обновить."""
    existing = await PackageNode.nodes.get_or_none(
        scan_id=scan_id,
        name=name,
        ecosystem=ecosystem,
    )
    if existing is not None:
        for key, value in fields.items():
            if value is not None:
                setattr(existing, key, value)
        await existing.save()
        return existing

    node = await PackageNode(
        scan_id=scan_id,
        name=name,
        ecosystem=ecosystem,
        **fields,
    ).save()
    return node


async def get_package_node(
    scan_id: int,
    name: str,
    ecosystem: str,
) -> PackageNode | None:
    """
    Возвращает узел Package или None. Используется для защиты от циклов.
    Будет использоваться краулером.
    """
    return await PackageNode.nodes.get_or_none(scan_id=scan_id, name=name, ecosystem=ecosystem)


async def update_package_node(
    scan_id: int,
    name: str,
    ecosystem: str,
    **fields,
) -> bool:
    """
    Обновляет поля узла Package. Возвращает True, если узел найден
    """
    node = await get_package_node(scan_id, name, ecosystem)
    if node is None:
        return False
    for key, value in fields.items():
        setattr(node, key, value)
    await node.save()
    return True


async def create_depends_on_edge(
    parent: PackageNode,
    child: PackageNode,
    constraint: str | None,
    dependency_type: str,
) -> None:
    """
    Создаёт связь DEPENDS_ON со свойствами версии и типа зависимости. Идемпотентно.
    """
    properties = {"constraint": constraint, "dependency_type": dependency_type}
    await parent.depends_on.connect(child, properties=properties)  # type: ignore[reportAttributeAccessIssue]


async def create_includes_edge(
    scan_node: ScanNode,
    package_node: PackageNode,
) -> None:
    """
    Связывает узел ScanNode с корневым узломи Package. Идемпотентно.
    """
    await scan_node.includes.connect(package_node)  # type: ignore[reportAttributeAccessIssue]


async def merge_subgraph(scan_id, nodes, edges) -> None:
    """
    Пакетно создает (или обновляет) узлы пакетов и связи зависимостей в графовой БД.

    Выполняет идемпотентную запись (MERGE) подграфа для указанного scan_id:
    сначала сохраняет все пакеты (Package), затем связывает их направленными
    ребрами (DEPENDS_ON). Не дублирует существующие узлы и связи при повторном вызове.
    """

    query = """//cypher
    // Распаковка списка узлов и создаём/обновляем их в базе
    UNWIND $prepared_nodes AS n
    MERGE (p:Package {scan_id: $scan_id, name: n.name, ecosystem: n.ecosystem})
    SET p += n.props

    // Схлопывает строки узлов в одну, чтобы не перемножить их со связями
    WITH count(p) AS _

    // Распаковка списка связей и соединяет созданные узлы
    UNWIND $edges AS e
    MATCH (parent:Package {scan_id: $scan_id, name: e.parent_name, ecosystem: e.parent_ecosystem})
    MATCH (child:Package {scan_id: $scan_id, name: e.child_name, ecosystem: e.child_ecosystem})
    MERGE (parent)-[r:DEPENDS_ON]->(child)
    SET r.constraint = e.constraint,
        // Если dependency_type не передан (null), ставим 'runtime' по умолчанию
        r.dependency_type = coalesce(e.dependency_type, 'runtime')
    """

    await adb.cypher_query(
        query,
        {"scan_id": scan_id, "prepared_nodes": nodes, "edges": edges},
    )


async def get_graph_by_scan_id(scan_id: int) -> tuple[list[dict], list[dict]]:
    """
    Возвращает узлы и их связи из БД по scan_id.

    Формат: (nodes, edges)
      - nodes: [{"name": str, "ecosystem": str, "version": str, ...}, ...]
      - edges: [{"parent_name": str, "parent_ecosystem": str, "child_name": str, "child_ecosystem": str, ...}, ...]
    """

    query = """//cypher
    // Берет все пакеты для конкретного сканирования
    MATCH (p:Package {scan_id: $scan_id})
    // Превращает каждый пакет в словарь со всеми его полями (properties)
    WITH collect(properties(p)) AS nodes
    // Ищет все направленные связи DEPENDS_ON между пакетами этого скана, если их нет - NULL
    OPTIONAL MATCH (a:Package {scan_id: $scan_id})-[r: DEPENDS_ON]->(b:Package {scan_id: $scan_id})
    WITH nodes, collect(
        // Если связей не было, CASE вернет NULL, а функция collect() его отбросит вернет пустой список
        CASE WHEN a IS NOT NULL AND b IS NOT NULL THEN {
            parent_name: a.name,
            parent_ecosystem: a.ecosystem,
            child_name: b.name,
            child_ecosystem: b.ecosystem,
            constraint: r.constraint,
            dependency_type: r.dependency_type
        } END
    ) AS edges
    // Возвращает два списка словарей
    RETURN nodes, edges
    """

    rows, _ = await adb.cypher_query(query, {"scan_id": scan_id})
    if not rows:
        return [], []

    nodes, edges = rows[0]
    return nodes, edges

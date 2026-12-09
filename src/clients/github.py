import asyncio
import logging
import os
from datetime import datetime

import httpx

from src.exceptions import GitHubClientError, NoCommitsError, RepoNotFoundError
from src.models.github import GitHubRepoInfo
from src.services.scoring import compute_bus_factor

GITHUB_API_URL = "https://api.github.com"
USER_AGENT = "nebraska-guy/0.1.0 (https://github.com/BRUT-n/nebraska-guy)"
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)

logger = logging.getLogger(__name__)


def _get_headers() -> dict[str, str]:
    """
    Возвращает заголовки с токеном (если он есть).
    Без токена запросы к GitHub ограничены сильнее.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _raise_rate_limit(response: httpx.Response) -> None:
    """
    Ловит лимит запросов и выбрасывает ошибку собирая заголовки от GitHub.
    remaining - сколько запросов осталось.
    reset - через сколько сброс лимита.
    """
    remaining = response.headers.get("x-ratelimit-remaining", "?")
    reset = response.headers.get("x-ratelimit-reset", "?")
    raise GitHubClientError(f"Rate limit exceeded! Remaining={remaining} | Reset={reset}")


async def _request(
    method: str,
    url: str,
    params: dict | None = None,
) -> httpx.Response | None:
    """
    Хелпер для выполнения запросов к GitHub.
    Возвращает Response или None, если ресурс не найден (404).
    Бросает GitHubClientError при сетевых ошибках, HTTP-ошибках и rate limit.
    """
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            response = await client.request(
                method=method, url=url, headers=_get_headers(), params=params
            )
    except httpx.TimeoutException as exc:
        raise GitHubClientError(f"Timeout for {url}") from exc
    except httpx.ConnectError as exc:
        raise GitHubClientError(f"Connection error for {url}") from exc

    if response.status_code == httpx.codes.NOT_FOUND:
        return None

    if response.status_code in (httpx.codes.FORBIDDEN, httpx.codes.TOO_MANY_REQUESTS):
        _raise_rate_limit(response)

    try:
        # ловит необработанные ошибки
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise GitHubClientError(f"HTTP {exc.response.status_code} for {url}") from exc
    return response


async def get_repo_base_info(owner: str, repo: str) -> GitHubRepoInfo:
    """
    Получает метаданные репозитория.
    None - если репо не найден.
    """
    url = f"{GITHUB_API_URL}/repos/{owner}/{repo}"
    response = await _request("GET", url)
    if response is None:
        raise RepoNotFoundError(f"Repo '{owner}/{repo}' not found on GitHub")

    data = response.json()
    pushed_at_raw = data.get("pushed_at")
    pushed_at_datetime = datetime.fromisoformat(pushed_at_raw) if pushed_at_raw else None
    open_issues_count = data.get("open_issues_count")

    return GitHubRepoInfo(
        owner=owner,
        name=repo,
        stars=data.get("stargazers_count", 0),
        archived=data.get("archived", False),
        pushed_at=pushed_at_datetime,
        open_issues_count=open_issues_count,
    )


# get_contributors_count
async def get_contributors(owner: str, repo: str) -> tuple[list[dict], int]:
    """
    Возвращает количество контрибьюторов или None, если репо не найден.
    """
    url = f"{GITHUB_API_URL}/repos/{owner}/{repo}/contributors"

    params = {"per_page": 100, "anon": "true"}

    response = await _request("GET", url, params)
    if response is None:
        raise RepoNotFoundError(f"Cannot get contributors: Repository '{owner}/{repo}' not found")

    data = response.json()

    # число контрибьюторов если страница одна
    total = len(data)
    if "last" in response.links:
        last_url = response.links["last"]["url"]
        page_number = httpx.URL(last_url).params.get("page")
        if page_number and page_number.isdigit():
            # число контрибьюторов если странци больше одной
            total = int(page_number) * 100

    return data, total


async def get_last_commit_at(owner: str, repo: str) -> datetime:
    """
    Возвращает дату последнего коммита или None, если коммитов нет.
    """
    url = f"{GITHUB_API_URL}/repos/{owner}/{repo}/commits"
    # параметр на самый свежий коммит
    params = {"per_page": 1}
    response = await _request("GET", url, params)
    if response is None:
        raise RepoNotFoundError(f"Cannot get last commit: Repository '{owner}/{repo}' not found")

    data = response.json()
    if not data:
        raise NoCommitsError(f"Repository '{owner}/{repo}' has no commits yet")

    commit_date_str = data[0]["commit"]["author"]["date"]
    return datetime.fromisoformat(commit_date_str)


async def fetch_repo_info_for_node(owner: str, repo: str) -> dict:
    """
    Собирает данные GitHub для узла PackageNode.
    last_commit_at заполняется сначала из инфо о пуше,
    но если есть информация о коммите, то перезаписывается.
    """
    full_node_data: dict = {"github_repo_url": f"https://github.com/{owner}/{repo}"}

    results = await asyncio.gather(
        get_repo_base_info(owner, repo),
        get_contributors(owner, repo),
        get_last_commit_at(owner, repo),
        return_exceptions=True,
    )
    repo_base_info, contributors_data, last_commit_info = results

    if isinstance(repo_base_info, GitHubRepoInfo):
        full_node_data["stars"] = repo_base_info.stars
        full_node_data["is_archived"] = repo_base_info.archived
        full_node_data["last_commit_at"] = repo_base_info.pushed_at
        full_node_data["open_issues_count"] = repo_base_info.open_issues_count
    elif isinstance(repo_base_info, GitHubClientError):
        logger.warning("Ошибка получения repo_base_info: %s. Репо не найден.", repo_base_info)

    if isinstance(contributors_data, RepoNotFoundError):
        logger.warning("Ошибка получения contributors_data: %s. Репо не найден.", contributors_data)
    elif isinstance(contributors_data, BaseException):
        logger.error("Ошибка при получении контрибьюторов: %s", contributors_data)
    elif contributors_data is not None:
        contributors_list, contributors_count = contributors_data
        full_node_data["contributors_count"] = contributors_count
        full_node_data["bus_factor"] = compute_bus_factor(contributors_list)

    if isinstance(last_commit_info, datetime):
        full_node_data["last_commit_at"] = last_commit_info
    elif isinstance(last_commit_info, GitHubClientError):
        logger.warning("Ошибка при получении last_commit_info: %s", last_commit_info)

    return full_node_data

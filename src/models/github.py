from datetime import datetime

from pydantic import BaseModel


class GitHubRepoInfo(BaseModel):
    """
    Метаданные репозитория GitHub.
    """

    owner: str
    name: str
    stars: int
    archived: bool
    pushed_at: datetime | None
    open_issues_count: int = 0

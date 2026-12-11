from django.shortcuts import render

from registry import harbor
from registry.catalog import BADGE_FILTERS, public_repositories


def explore(request):
    query = request.GET.get("q", "")
    badge = request.GET.get("badge", "")
    if badge not in BADGE_FILTERS:
        badge = ""
    repositories = []
    error = ""
    try:
        repositories = public_repositories(query, badge)
    except harbor.HarborError:
        error = "Harbor is not reachable."
    return render(
        request,
        "registry/explore.html",
        {
            "repositories": repositories,
            "query": query.strip(),
            "badge": badge,
            "badges": BADGE_FILTERS,
            "error": error,
        },
    )

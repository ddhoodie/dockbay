from registry.models import User


def search_ordinary_users(query):
    users = User.objects.filter(is_staff=False, is_superuser=False)
    query = query.strip()
    if query:
        users = users.filter(username__icontains=query)
    return users.order_by("username")

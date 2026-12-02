"""Small builder for snapshots used in tests."""

from gitlab_team_sync.model import Grant, Invite, Node, Snapshot, User


class Tree:
    def __init__(self, root: str = "top") -> None:
        self.nodes = {"g1": Node("g1", root, None)}
        self.users: dict[int, User] = {}
        self.grants: list[Grant] = []
        self.invites: list[Invite] = []
        self._next = 2
        self.keys = {root: "g1"}

    def _add(self, kind: str, path: str) -> str:
        parent_path = path.rsplit("/", 1)[0]
        key = f"{kind}{self._next}"
        self._next += 1
        self.nodes[key] = Node(key, path, self.keys[parent_path])
        self.keys[path] = key
        return key

    def group(self, path: str) -> str:
        return self._add("g", path)

    def project(self, path: str) -> str:
        return self._add("p", path)

    def user(self, uid: int, *, bot: bool = False, active: bool = True) -> int:
        self.users[uid] = User(uid, f"user{uid}", bot, active)
        return uid

    def grant(self, path: str, uid: int, level: int, expires_at: str | None = None) -> None:
        if uid not in self.users:
            self.user(uid)
        self.grants.append(Grant(self.keys[path], uid, level, expires_at))

    def invite(self, target: str, group: str, level: int) -> None:
        self.invites.append(Invite(self.keys[target], self.keys[group], level))

    def snap(self, oracle: dict | None = None) -> Snapshot:
        return Snapshot("g1", dict(self.nodes), dict(self.users), list(self.grants), list(self.invites),
                        {self.keys[p]: m for p, m in (oracle or {}).items()})


def random_tree(seed: int) -> Tree:
    """A random group tree with grants, bots and invites; the same seed always gives the same tree."""
    import random

    from gitlab_team_sync.model import DEVELOPER, GUEST, MAINTAINER, OWNER, REPORTER
    rnd = random.Random(seed)
    t = Tree()
    groups = ["top"]
    for i in range(rnd.randint(1, 8)):
        g = f"{rnd.choice(groups)}/g{i}"; t.group(g); groups.append(g)
    projects = []
    for i in range(rnd.randint(1, 10)):
        p = f"{rnd.choice(groups)}/p{i}"; t.project(p); projects.append(p)
    levels = [GUEST, REPORTER, DEVELOPER, MAINTAINER, OWNER]
    for uid in range(1, rnd.randint(2, 8)):
        t.user(uid, bot=rnd.random() < 0.15)
        for _ in range(rnd.randint(0, 4)):
            t.grant(rnd.choice(groups + projects), uid, rnd.choice(levels))
    for _ in range(rnd.randint(0, 5)):
        t.invite(rnd.choice(groups + projects), rnd.choice(groups), rnd.choice(levels))
    return t

"""入籍考试（Leben in Deutschland / Einbürgerungstest）刷题。约定与踩坑见 docs/lid.md。

已归档（2026-12-04 考完）：机制与题库保留，导航收进「归档」组；重新启用见 docs/lid.md 开头。
"""

from app.core.module import Module, NavItem
from app.features.lid.router import router

MODULE = Module(
    id="lid", title="入籍考试",
    routers=[router],
    nav=[NavItem("lid", "入籍考试", "📝", group="archive", order=10)],
)

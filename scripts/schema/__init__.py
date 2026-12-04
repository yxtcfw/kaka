"""数据契约校验器包：navlinks v4 等生产契约的门禁实现。"""

from .validate_navlinks import validate_navlinks, validate_navlinks_file, nav_id_suffix

__all__ = ["validate_navlinks", "validate_navlinks_file", "nav_id_suffix"]

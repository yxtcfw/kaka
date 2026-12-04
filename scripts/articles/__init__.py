"""articles —— 文章创作闭环（N6）。

纪律：事实层来自 nav 详情页正文，配置开启时可加入已审核人工稿作参考答案（带 sourceId）；
不存在信源集合与分级；站外链接只作出口；创作输入为内容树 + 事实层 + prompt 风格；模型有能力
可自行补充背景、无能力则跳过，不落盘、不进事实层、不产数字；模型只写结构与
表达，id/署名/URL 由脚本注入；质量失败跳过不写兜底模板。
"""
from __future__ import annotations

from .briefs import (BRIEF_FIELDS, DEFAULT_BRIEF_CONFIG, build_brief_prompt,
                     compose_brief, deterministic_brief, load_brief_config,
                     normalize_brief)
from .facts import (build_fact_sheet, build_material_pack, fact_sheet_digest,
                    load_fact_config, manual_reference_for_node,
                    numeric_facts_from_pages, rank_nav_pages_for_node)
from .link_topics import (STAGE as LINK_TOPICS_STAGE, DEFAULT_RULES as DEFAULT_LINK_RULES,
                          load_rules as load_link_rules, plan_links, run_link_topics)
from .quality import (DEFAULT_QUALITY_CONFIG, check_content_quality,
                      load_quality_config, quality_failure)
from .run import (STAGE, DEFAULT_RULES, _nav_details_passed,
                  _next_article_id, _rotation_order, _question_ids,
                  run_write_articles)
from .writer import (DEFAULT_ARTICLE_CONFIG, build_article_prompt,
                     build_article_schema, compose_bundle, load_article_config,
                     normalize_bundle)

__all__ = [
    "STAGE", "DEFAULT_RULES", "BRIEF_FIELDS", "DEFAULT_BRIEF_CONFIG", "DEFAULT_QUALITY_CONFIG",
    "LINK_TOPICS_STAGE", "DEFAULT_LINK_RULES", "load_link_rules", "plan_links", "run_link_topics",
    "DEFAULT_ARTICLE_CONFIG", "build_article_prompt", "build_article_schema",
    "build_brief_prompt",
    "build_fact_sheet", "build_material_pack", "check_content_quality",
    "compose_brief", "compose_bundle", "deterministic_brief", "fact_sheet_digest",
    "load_article_config", "load_brief_config", "load_fact_config",
    "load_quality_config", "manual_reference_for_node",
    "normalize_brief", "normalize_bundle",
    "numeric_facts_from_pages", "quality_failure", "rank_nav_pages_for_node",
    "run_write_articles",
    "_nav_details_passed",
    "_next_article_id",
    "_rotation_order",
    "_question_ids",
]

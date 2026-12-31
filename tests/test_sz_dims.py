# -*- coding: utf-8 -*-
"""商智维度缓存：getDims 某次只回半个类目树时，不能丢掉账号历史上见过的类目。

2026-11 事故：雨润禾的「冻豆腐/豆干」类目（叶子 42072，只有纳豆一个 SKU）在
11/04~11/23 的按天数据里整类丢失（473 件），商智当前区间查询却有；样例
`SzSession` 捕获的维度要按账号与历史并集，防止再次整类漏抓。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jd_roi import scrape_sz, settings  # noqa: E402


def main() -> int:
    old_dir = settings.DATA_DIR
    tmp = Path(tempfile.mkdtemp(prefix="sz-dims-"))
    settings.DATA_DIR = tmp
    try:
        assert scrape_sz.load_known_dims("b") == {"brands": [], "cates": []}
        scrape_sz.remember_dims("b", ["736315"], ["13578", "42072"])
        assert scrape_sz.load_known_dims("b") == {"brands": ["736315"],
                                                 "cates": ["13578", "42072"]}
        # 再来一次只有半个类目树的捕获：并集后仍保留 42072
        got = scrape_sz.load_known_dims("b")
        scrape_sz.remember_dims("b", ["736315"], ["13578"])
        assert scrape_sz.load_known_dims("b")["cates"] == ["13578", "42072"]
        # 新类目追加、不覆盖旧的
        scrape_sz.remember_dims("b", ["736315"], ["99999"])
        cates = scrape_sz.load_known_dims("b")["cates"]
        assert cates == ["13578", "42072", "99999"], cates
        # 不同账号互不影响
        assert scrape_sz.load_known_dims("main")["cates"] == []
        assert got["cates"] == ["13578", "42072"]
    finally:
        settings.DATA_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS 商智维度缓存：按账号并集累积，半个类目树不丢历史类目")
    return 0


if __name__ == "__main__":
    sys.exit(main())

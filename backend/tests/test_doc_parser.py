"""测试 doc_parser — 文档解析纯函数，使用 tmp_path 创建测试文件"""

import pandas as pd

from app.utils.doc_parser import (
    DATA_FILE_EXTENSIONS,
    TEXT_EXTRACT_EXTENSIONS,
    extract_table_preview,
    merge_extracted_texts,
)

# ============================================================
# extract_table_preview
# ============================================================


class TestExtractTablePreview:
    def test_csv_preview(self, tmp_path):
        csv_path = tmp_path / "test.csv"
        pd.DataFrame({"A": [1, 2, 3], "B": [4, 5, 6]}).to_csv(csv_path, index=False)
        result = extract_table_preview(str(csv_path))
        assert "A" in result
        assert "B" in result
        assert result.count("\n") > 1

    def test_xlsx_preview(self, tmp_path):
        xlsx_path = tmp_path / "test.xlsx"
        pd.DataFrame({"名称": ["甲", "乙"], "数值": [10.5, 20.3]}).to_excel(xlsx_path, index=False)
        result = extract_table_preview(str(xlsx_path))
        assert "名称" in result
        assert "甲" in result
        assert "乙" in result

    def test_empty_csv(self, tmp_path):
        csv_path = tmp_path / "empty.csv"
        csv_path.write_text("a,b\n", encoding="utf-8")
        result = extract_table_preview(str(csv_path))
        assert isinstance(result, str)

    def test_nonexistent_file(self, tmp_path):
        result = extract_table_preview(str(tmp_path / "nope.csv"))
        assert result == ""

    def test_csv_max_rows_limited(self, tmp_path):
        csv_path = tmp_path / "large.csv"
        rows = pd.DataFrame({"x": range(100)})
        rows.to_csv(csv_path, index=False)
        result = extract_table_preview(str(csv_path), max_rows=10)
        # 行数被截断
        assert len(result.split("\n")) <= 15  # header + 10 rows + ...

    def test_invalid_file(self, tmp_path):
        bad_path = tmp_path / "bad.csv"
        bad_path.write_bytes(b"\xff\xfe\x00\x01")
        result = extract_table_preview(str(bad_path))
        assert isinstance(result, str)  # 不崩溃即可

    def test_xls_extension(self, tmp_path):
        xls_path = tmp_path / "data.xls"
        # 不存在的 .xls 文件应返回空
        result = extract_table_preview(str(xls_path))
        assert result == ""

    def test_chinese_column_names(self, tmp_path):
        csv_path = tmp_path / "cn.csv"
        pd.DataFrame({"城市": ["北京", "上海"], "GDP": [4000, 4500]}).to_csv(csv_path, index=False)
        result = extract_table_preview(str(csv_path))
        assert "城市" in result
        assert "北京" in result
        assert "上海" in result


# ============================================================
# merge_extracted_texts
# ============================================================


class TestMergeExtractedTexts:
    def test_merge_multiple_files(self):
        parsed = [
            {"filename": "a.pdf", "extracted_text": "内容A", "char_count": 3, "extension": "pdf"},
            {"filename": "b.docx", "extracted_text": "内容B", "char_count": 3, "extension": "docx"},
        ]
        result = merge_extracted_texts(parsed)
        assert "a.pdf" in result
        assert "内容A" in result
        assert "b.docx" in result
        assert "内容B" in result

    def test_merge_single_file(self):
        parsed = [
            {
                "filename": "test.pdf",
                "extracted_text": "单独内容",
                "char_count": 4,
                "extension": "pdf",
            }
        ]
        result = merge_extracted_texts(parsed)
        assert "单独内容" in result

    def test_merge_empty_list(self):
        result = merge_extracted_texts([])
        assert result == ""

    def test_merge_with_empty_text(self):
        parsed = [
            {"filename": "a.pdf", "extracted_text": "", "char_count": 0, "extension": "pdf"},
            {"filename": "b.pdf", "extracted_text": "有内容", "char_count": 3, "extension": "pdf"},
        ]
        result = merge_extracted_texts(parsed)
        assert "有内容" in result

    def test_merge_with_none_text(self):
        parsed = [
            {"filename": "a.pdf", "extracted_text": None, "char_count": 0, "extension": "pdf"}
        ]
        result = merge_extracted_texts(parsed)
        assert isinstance(result, str)


# ============================================================
# 常量检查
# ============================================================


class TestConstants:
    def test_text_extract_extensions(self):
        assert ".pdf" in TEXT_EXTRACT_EXTENSIONS
        assert ".docx" in TEXT_EXTRACT_EXTENSIONS
        assert ".doc" in TEXT_EXTRACT_EXTENSIONS
        assert ".txt" not in TEXT_EXTRACT_EXTENSIONS

    def test_data_file_extensions(self):
        assert ".xlsx" in DATA_FILE_EXTENSIONS
        assert ".csv" in DATA_FILE_EXTENSIONS
        assert ".xls" in DATA_FILE_EXTENSIONS
        assert ".pdf" not in DATA_FILE_EXTENSIONS

    def test_no_overlap(self):
        assert TEXT_EXTRACT_EXTENSIONS.isdisjoint(DATA_FILE_EXTENSIONS)

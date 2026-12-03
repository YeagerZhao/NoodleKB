import pytest

from noodlekb.lexical import lexical_tokens, query_expression


def test_shared_normalization_chinese_case_and_identifier():
    document = lexical_tokens("支持向量机 ＳＶＭ sync_markdown C++")
    assert "向量" in document and "支持" in document
    assert "svm" in document
    assert "sync_markdown" in document and "sync" in document and "markdown" in document
    assert "ident" + "sync_markdown".encode().hex() in document
    assert "ident" + "c++".encode().hex() in document
    assert lexical_tokens("SVM svm").count("svm") == 2
    assert query_expression("SVM svm") == "svm"


@pytest.mark.parametrize("value", ["' | ! DROP TABLE files; --", "x':* & secret", "!!!"])
def test_query_is_generated_from_words_not_user_operators(value):
    expression = query_expression(value)
    assert not any(char in expression for char in "'!:;&-*")
    assert len(expression.split(" | ")) <= 64

import pytest

from codepilot.webhook import WebhookPayloadTooLarge, read_bounded_webhook_body


def run(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError("body reader unexpectedly yielded for I/O")


def stream_chunks(chunks, consumed):
    async def stream():
        for chunk in chunks:
            consumed.append(len(chunk))
            yield chunk
    return stream()


def test_bounded_reader_rejects_oversized_declared_length_before_reading():
    consumed = []
    with pytest.raises(WebhookPayloadTooLarge):
        run(read_bounded_webhook_body(stream_chunks([b"ignored"], consumed), "11", limit=10))
    assert consumed == []


@pytest.mark.parametrize("content_length", [None, "", "-1", "+1", "1.0", "abc", "１２"])
def test_bounded_reader_rejects_missing_or_invalid_content_length_before_reading(content_length):
    consumed = []
    with pytest.raises(ValueError, match="content length"):
        run(read_bounded_webhook_body(stream_chunks([b"ignored"], consumed), content_length))
    assert consumed == []


def test_bounded_reader_rejects_short_read():
    with pytest.raises(ValueError, match="does not match"):
        run(read_bounded_webhook_body(stream_chunks([b"abc"], []), "4"))


def test_bounded_reader_rejects_actual_stream_over_limit():
    with pytest.raises(WebhookPayloadTooLarge):
        run(read_bounded_webhook_body(stream_chunks([b"123456", b"78901"], []), "11", limit=10))


def test_bounded_reader_accepts_exact_declared_body():
    assert run(read_bounded_webhook_body(stream_chunks([b"ab", b"cd"], []), "4", limit=4)) == b"abcd"

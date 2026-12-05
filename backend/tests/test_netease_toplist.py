import json

import httpx2
import pytest

from wanwan.infrastructure.providers.netease_toplist import (
    TOPLIST_URL,
    ToplistUpstreamError,
    load_toplist,
    parse_toplist,
)


def test_toplist_prefers_embedded_data_and_keeps_node_response_fields():
    entries = [
        {
            "id": 42,
            "name": "万万",
            "artists": [{"name": "赵英俊"}, {"name": "合唱"}],
            "album": {
                "name": "原声",
                "picUrl": "https://p1.music.126.net/cover.jpg?param=200y200&v=2",
            },
            "duration": 120000,
        },
        {"id": 43},
        {"name": "缺歌曲编号"},
    ]
    result = parse_toplist(
        '<h2 class="f-ff2">网易云音乐 热歌榜</h2>'
        f'<textarea id="song-list-pre-data">{json.dumps(entries)}</textarea>'
        '<div id="song-list-pre-cache"><ul class="f-hide">'
        '<li><a href="/song?id=9">隐藏歌曲</a></li></ul></div>'
    )
    assert result == {
        "id": "3778678",
        "name": "热歌榜",
        "songs": [
            {
                "id": "42",
                "source": "netease",
                "name": "万万",
                "artist": "赵英俊 / 合唱",
                "album": "原声",
                "pic": "https://p1.music.126.net/cover.jpg?v=2",
                "duration": 120000,
            },
            {"id": "43", "source": "netease", "name": "未知歌曲", "artist": "未知歌手"},
        ],
    }


def test_toplist_falls_back_to_hidden_links_and_bounds_the_snapshot():
    links = "".join(f'<a href="/song?id={i}">曲目 {i}</a>' for i in range(1, 203))
    result = parse_toplist(
        '<textarea id="song-list-pre-data">invalid</textarea>'
        f'<div id="song-list-pre-cache"><ul class="f-hide">{links}</ul></div>'
    )
    assert result["name"] == "热榜"
    assert [song["id"] for song in result["songs"]] == [str(i) for i in range(1, 201)]


@pytest.mark.parametrize(
    ("status", "content"),
    [(302, b""), (429, b""), (200, b"broken"), (200, b"x" * (4 * 1024 * 1024 + 1))],
)
def test_toplist_rejects_unsuccessful_and_unusable_responses(status, content):
    def respond(request):
        assert str(request.url) == TOPLIST_URL
        return httpx2.Response(
            status, headers={"Location": "https://example.com"}, content=content
        )

    with (
        httpx2.Client(transport=httpx2.MockTransport(respond)) as client,
        pytest.raises(ToplistUpstreamError),
    ):
        load_toplist(client)

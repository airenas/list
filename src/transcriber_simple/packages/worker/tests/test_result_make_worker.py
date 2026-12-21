"""Number restoration in the result worker."""

import json

import httpx
import pytest
from common.worker.config import Settings, WorkerSettings
from pydantic import ValidationError
from worker.number_normalizer import NormalizationResult, NumberNormalizer
from worker.result_make_worker import (
    ResultMakeWorker,
    Speakers,
    SpeakerWord,
    add_numbers_to_speakers,
    make_lattice,
    make_speaker_words,
    make_text,
    prepare_number_normalize_inputs,
)


async def test_normalize_batches_texts():
    texts = ["per dvidešimt penkias", "sekundes"]
    payload = [{"text": text} for text in texts]
    response = [
        {
            "result": "per 25",
            "spans": [
                {"from": 0, "to": 0, "text": "per"},
                {"from": 1, "to": 2, "text": "25"},
            ],
        },
        {"result": "sek.", "spans": [{"from": 0, "to": 0, "text": "sek."}]},
    ]

    def respond(request):
        assert request.url.params["full"] == "1"
        assert json.loads(request.content) == payload
        return httpx.Response(200, json=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await NumberNormalizer("http://service/invnorm_num").normalize(
            client, texts
        )

    assert [result.result for result in results] == ["per 25", "sek."]
    assert [(span.start, span.end, span.text) for span in results[0].spans] == [
        (0, 0, "per"),
        (1, 2, "25"),
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {"result": "3", "spans": []},
        ["invalid"],
        [{"result": "3", "spans": [{"from": "0", "to": 0, "text": "3"}]}],
        [{"spans": []}],
    ],
)
async def test_normalize_rejects_invalid_responses(payload):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises((ValueError, ValidationError)):
            await NumberNormalizer("http://service/invnorm_num").normalize(
                client, ["trys"]
            )


async def test_normalize_propagates_service_errors():
    transport = httpx.MockTransport(lambda request: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await NumberNormalizer("http://service/invnorm_num").normalize(
                client, ["trys"]
            )


def test_add_numbers_preserves_span_times_and_speakers():
    speakers = [
        Speakers(
            "S0000",
            [
                SpeakerWord("per", 0, 0.1, "S0000"),
                SpeakerWord("dvidešimt", 0.1, 0.5, "S0000"),
                SpeakerWord("penkias", 0.5, 0.9, "S0000"),
            ],
        ),
        Speakers("S0001", [SpeakerWord("sekundes", 0.9, 1.5, "S0001")]),
    ]
    assert prepare_number_normalize_inputs(speakers) == [
        "per dvidešimt penkias",
        "sekundes",
    ]
    results = [
        NormalizationResult.model_validate(
            {
                "result": "per 25",
                "spans": [
                    {"from": 0, "to": 0, "text": "per"},
                    {"from": 1, "to": 2, "text": "25"},
                ],
            }
        ),
        NormalizationResult.model_validate(
            {"result": "sek.", "spans": [{"from": 0, "to": 0, "text": "sek."}]}
        ),
    ]
    restored = add_numbers_to_speakers(speakers, results)
    assert restored == [
        Speakers(
            "S0000",
            [
                SpeakerWord("per", 0, 0.1, "S0000"),
                SpeakerWord("25", 0.1, 0.9, "S0000"),
            ],
        ),
        Speakers("S0001", [SpeakerWord("sek.", 0.9, 1.5, "S0001")]),
    ]
    assert make_text(restored) == "per 25\nsek."
    assert make_lattice(restored) == (
        "# 1 S0000\n1 0 0.1 per\n1 0.1 0.9 25\n# 1 S0001\n1 0.9 1.5 sek.\n"
    )


def test_add_numbers_long_decimal_span():
    original = (
        "nubėgo per tris minutes ir dešimt bei du tūkstančius "
        "keturiasdešimt penkias dešimtūkstantąsias sekundės"
    )
    words = [
        SpeakerWord(word, float(i), float(i + 1), "S0000")
        for i, word in enumerate(original.split())
    ]
    result = NormalizationResult.model_validate(
        {
            "result": "nubėgo per 3 min. ir 10,2045 sek.",
            "spans": [
                {"from": 0, "to": 0, "text": "nubėgo"},
                {"from": 1, "to": 1, "text": "per"},
                {"from": 2, "to": 2, "text": "3"},
                {"from": 3, "to": 3, "text": "min."},
                {"from": 4, "to": 4, "text": "ir"},
                {"from": 5, "to": 11, "text": "10,2045"},
                {"from": 12, "to": 12, "text": "sek."},
            ],
        }
    )
    restored = add_numbers_to_speakers([Speakers("S0000", words)], [result])
    assert make_text(restored) == "nubėgo per 3 min. ir 10,2045 sek."
    assert restored[0].words[5] == SpeakerWord("10,2045", 5.0, 12.0, "S0000")


def test_add_numbers_rejects_mismatched_results_and_out_of_bounds_spans():
    speakers = [Speakers("S0000", [SpeakerWord("trys", 0, 1, "S0000")])]
    with pytest.raises(ValueError, match="length mismatch"):
        add_numbers_to_speakers(speakers, [])
    result = NormalizationResult.model_validate(
        {"result": "3", "spans": [{"from": 0, "to": 1, "text": "3"}]}
    )
    with pytest.raises(ValueError, match="out of bounds"):
        add_numbers_to_speakers(speakers, [result])


def test_make_speaker_words_and_empty_transcript():
    assert make_speaker_words({"tokens": [], "timestamps": []}, None, None) == []
    assert make_speaker_words(
        {"tokens": ["vienas", " du", "desimt"], "timestamps": [0.0, 1.0, 1.5]},
        2.0,
        None,
    ) == [
        Speakers(
            "S0000",
            [
                SpeakerWord("vienas", 0.0, 1.0, "S0000"),
                SpeakerWord("dudesimt", 1.0, 2.0, "S0000"),
            ],
        )
    ]


@pytest.mark.parametrize("url", [None, "", "not-a-url", "ftp://service"])
def test_result_worker_requires_http_service_url(url):
    settings = Settings(worker=WorkerSettings(invnorm_url=url))
    with pytest.raises(ValueError, match="WORKER_INVNORM_URL"):
        ResultMakeWorker(settings, None)

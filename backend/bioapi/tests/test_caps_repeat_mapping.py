"""反復配列があっても、参照と比較の対応付けが別コピーへ移らないことを確かめる（配列はすべて合成）。"""
import random
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from Bio.Seq import Seq

from app.services import blast_service, caps_service

REPEAT_LEN = 1000
SPACER_LEN = 700


def _random_dna(rng, length):
    return "".join(rng.choices("ACGT", k=length))


def _mutate(rng, seq, every):
    """every 塩基ごとに 1 塩基を必ず別の塩基へ置き換える。"""
    out = list(seq)
    for i in range(every // 2, len(out), every):
        out[i] = rng.choice([b for b in "ACGT" if b != out[i]])
    return "".join(out)


def _repeat_region():
    """98% 一致の 1 kb 反復を先頭と後半に 1 コピーずつ持つ領域。"""
    rng = random.Random(20261224)
    copy1 = _random_dna(rng, REPEAT_LEN)
    copy2 = _mutate(rng, copy1, 50)
    return copy1, _random_dna(rng, SPACER_LEN), copy2, _random_dna(rng, 300)


def _hsp(query, subject, qstart, sstart, length):
    """ギャップの無い順方向 HSP を、blastn の表形式 1 行にする。"""
    q = query[qstart - 1:qstart - 1 + length]
    s = subject[sstart - 1:sstart - 1 + length]
    ident = 100 * sum(a == b for a, b in zip(q, s)) / length
    return f"{qstart}\t{qstart + length - 1}\t{sstart}\t{sstart + length - 1}\t{length}\t{ident:.3f}\t{q}\t{s}"


def _fake_blastn(monkeypatch, lines):
    monkeypatch.setattr(blast_service, "_blast_bin", lambda name: name)
    monkeypatch.setattr(
        caps_service.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="\n".join(lines) + "\n", stderr=""),
    )


def test_identical_sequences_with_a_leading_repeat_map_to_themselves(monkeypatch):
    seq = "".join(_repeat_region())
    second = REPEAT_LEN + SPACER_LEN + 1
    _fake_blastn(monkeypatch, [
        _hsp(seq, seq, 1, 1, len(seq)),
        _hsp(seq, seq, 1, second, REPEAT_LEN),
        _hsp(seq, seq, second, 1, REPEAT_LEN),
    ])
    a_to_b, coverage = caps_service._blast_align_map(seq, seq)
    assert a_to_b == list(range(1, len(seq) + 1))
    assert coverage == 1.0
    assert caps_service._count_mismatches_in_range(seq, seq, a_to_b, 1, len(seq)) == (0, None)


def test_repeat_missing_from_the_alternate_is_left_unmapped(monkeypatch):
    # 比較側は 2 コピー目を欠く。参照の 2 コピー目を 1 コピー目へ対応付けてはいけない。
    copy1, spacer, copy2, tail = _repeat_region()
    ref, alt = copy1 + spacer + copy2 + tail, copy1 + spacer + tail
    second = REPEAT_LEN + SPACER_LEN + 1
    _fake_blastn(monkeypatch, [
        _hsp(ref, alt, 1, 1, REPEAT_LEN + SPACER_LEN),
        _hsp(ref, alt, second, 1, REPEAT_LEN),
        _hsp(ref, alt, second + REPEAT_LEN, second, len(tail)),
    ])
    a_to_b, coverage = caps_service._blast_align_map(ref, alt)
    assert a_to_b[:second - 1] == list(range(1, second))
    assert a_to_b[second - 1:second - 1 + REPEAT_LEN] == [None] * REPEAT_LEN
    assert a_to_b[second - 1 + REPEAT_LEN:] == list(range(second, len(alt) + 1))
    assert coverage == pytest.approx(len(alt) / len(ref))


def test_overlapping_hsps_are_trimmed_and_keep_increasing_positions(monkeypatch):
    # 比較側に 200 bp の挿入。2 つの HSP が参照側で 30 bp 重なっていても、対応は単調に増える。
    rng = random.Random(1)
    ref = _random_dna(rng, 1200)
    alt = ref[:600] + _random_dna(rng, 200) + ref[600:]
    _fake_blastn(monkeypatch, [
        _hsp(ref, alt, 1, 1, 600),
        _hsp(ref, alt, 571, 771, 630),
    ])
    a_to_b, coverage = caps_service._blast_align_map(ref, alt)
    assert a_to_b == list(range(1, 601)) + list(range(801, 1401))
    assert coverage == 1.0


def test_inverted_hsp_is_not_used_as_a_correspondence(monkeypatch):
    rng = random.Random(2)
    left, middle, right = (_random_dna(rng, n) for n in (500, 200, 500))
    ref, alt = left + middle + right, left + str(Seq(middle).reverse_complement()) + right
    inverted = f"501\t700\t700\t501\t200\t100.000\t{middle}\t{middle}"
    _fake_blastn(monkeypatch, [_hsp(ref, alt, 1, 1, 500), inverted, _hsp(ref, alt, 701, 701, 500)])
    a_to_b, _coverage = caps_service._blast_align_map(ref, alt)
    assert a_to_b == list(range(1, 501)) + [None] * 200 + list(range(701, 1201))


def test_equal_length_products_are_compared_directly():
    same = caps_service._differs_only_by_ambiguity
    assert same("ACGT", "ACGT")
    assert same("ACNT", "ACGT")
    assert not same("ACGT", "ACCT")
    assert not same("ACGT", "ACG")


def _design(monkeypatch, seq, right_end):
    """参照と比較に同じ配列を渡し、先頭から right_end までの 1 ペアだけで CAPS を設計する。"""
    primer_len = 20
    monkeypatch.setattr(blast_service, "fetch_sequence_local_db", lambda *_a, **_k: seq)
    monkeypatch.setattr(blast_service, "infer_db_type", lambda _db: "nucl")
    monkeypatch.setattr(blast_service, "get_blast_version", lambda: "test")
    monkeypatch.setattr(blast_service, "run_blastn_batch_local", lambda queries, *_a, **_k: [[] for _ in queries])
    monkeypatch.setattr(caps_service.primer_service, "get_primer3_version", lambda: "test")
    monkeypatch.setattr(caps_service.primer_service, "design_primers", lambda **_k: [{
        "index": 0,
        "left_sequence": seq[:primer_len],
        "right_sequence": caps_service._rev_comp(seq[right_end - primer_len:right_end]),
        "left_start": 1, "left_length": primer_len,
        "right_start": right_end - primer_len + 1, "right_length": primer_len,
        "product_size": right_end,
    }])
    return caps_service.design_caps_markers(
        ref_db="ref", ref_entry="chr", ref_start=1, ref_end=len(seq), alt_db="alt",
        map_alt_by_blast=False, alt_entry="chr", alt_start=1, alt_end=len(seq), alt_strand="plus",
        product_min=100, product_max=2000, primer_num_return=1, max_markers=50,
        enzymes=[], enzymes_per_primer=50, max_cuts_per_allele=50, min_fragment_len=1,
        require_perfect_primers_in_alt=False, blast_check_dbs=[], blast_num_threads=1,
        blast_max_target_seqs=10, opt_tm=60, min_tm=57, max_tm=63, primer_min_size=None,
        primer_opt_size=None, primer_max_size=None, primer_min_gc=None, primer_max_gc=None,
        primer_salt_monovalent=None, primer_dna_conc=None,
    )


def test_identical_sequences_yield_no_caps_markers(monkeypatch):
    seq = "".join(_repeat_region())
    second = REPEAT_LEN + SPACER_LEN + 1
    _fake_blastn(monkeypatch, [
        _hsp(seq, seq, 1, 1, len(seq)),
        _hsp(seq, seq, 1, second, REPEAT_LEN),
        _hsp(seq, seq, second, 1, REPEAT_LEN),
    ])
    result = _design(monkeypatch, seq, right_end=REPEAT_LEN)
    assert result["primer_pairs_generated"] == 1
    assert result["markers"] == []


@pytest.mark.skipif(shutil.which("blastn") is None, reason="blastn が無い環境")
def test_identical_sequences_map_to_themselves_with_real_blastn():
    seq = "".join(_repeat_region())
    a_to_b, coverage = caps_service._blast_align_map(seq, seq)
    assert a_to_b == list(range(1, len(seq) + 1))
    assert coverage == 1.0

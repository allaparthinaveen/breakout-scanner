"""Fixture tests for types.py and every row of the Section 5 missing-data table."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from options.core.data_quality import (
    RejectionReason,
    RejectionTracker,
    check_chain_complete,
    check_contract_multiplier,
    check_earnings_event,
    check_executable_quote,
    check_greeks_available,
    check_iv_available,
    check_snapshot_freshness,
    classify_quote_quality,
    combine_quality_statuses,
)
from options.core.types import (
    ChainSnapshot,
    Contract,
    DataFeed,
    DataQualityStatus,
    EarningsEvent,
    EarningsTiming,
    Greeks,
    Market,
    OptionRight,
    Quote,
    TradeLeg,
)

UTC = timezone.utc
AS_OF = datetime(2026, 5, 5, 19, 55, 0, tzinfo=UTC)


def _sample_contract(*, multiplier: int | None = 100) -> Contract:
    return Contract(
        symbol="XYZ260515C00140000",
        underlying="XYZ",
        market=Market.US,
        expiry=date(2026, 5, 15),
        strike=140.0,
        right=OptionRight.CALL,
        multiplier=multiplier,
        is_monthly=True,
    )


def _sample_quote(**overrides: object) -> Quote:
    base = dict(
        contract=_sample_contract(),
        bid=4.20,
        ask=4.40,
        bid_size=10,
        ask_size=10,
        iv=0.50,
        greeks=Greeks(delta=0.5, gamma=0.03, theta=-0.1, vega=0.12),
        quote_ts=AS_OF - timedelta(seconds=10),
        feed=DataFeed.OPRA,
    )
    base.update(overrides)
    return Quote(**base)  # type: ignore[arg-type]


def test_missing_fields_stay_none_never_synthesized() -> None:
    q = Quote(contract=_sample_contract())
    assert q.bid is None
    assert q.ask is None
    assert q.mid is None
    assert q.spread is None
    assert q.spread_pct_of_mid is None
    assert q.iv is None
    assert q.greeks is None


def test_buyer_only_trade_leg_rejects_non_positive_quantity() -> None:
    with pytest.raises(ValueError, match="> 0"):
        TradeLeg(contract=_sample_contract(), quantity=0)
    with pytest.raises(ValueError, match="> 0"):
        TradeLeg(contract=_sample_contract(), quantity=-1)


def test_missing_data_table_row_1_missing_iv() -> None:
    res = check_iv_available(_sample_quote(iv=None))
    assert res.is_rejected
    assert RejectionReason.MISSING_IV in res.reasons

    ok = check_iv_available(_sample_quote(iv=0.42))
    assert ok.status == DataQualityStatus.VERIFIED


def test_missing_data_table_row_2_missing_bid_or_ask() -> None:
    res_bid = check_executable_quote(_sample_quote(bid=None))
    assert res_bid.is_rejected
    assert RejectionReason.MISSING_BID_OR_ASK in res_bid.reasons

    res_ask = check_executable_quote(_sample_quote(ask=None))
    assert res_ask.is_rejected
    assert RejectionReason.MISSING_BID_OR_ASK in res_ask.reasons


def test_missing_data_table_row_3_missing_greeks() -> None:
    res_none = check_greeks_available(_sample_quote(greeks=None))
    assert res_none.is_rejected
    assert RejectionReason.MISSING_GREEKS in res_none.reasons

    res_partial = check_greeks_available(
        _sample_quote(greeks=Greeks(delta=0.5, gamma=None, theta=-0.1, vega=0.1))
    )
    assert res_partial.is_rejected
    assert RejectionReason.MISSING_GREEKS in res_partial.reasons


def test_missing_data_table_row_4_stale_quote_and_degraded_bands() -> None:
    # Fresh (<= 60s)
    fresh = check_snapshot_freshness(_sample_quote(quote_ts=AS_OF - timedelta(seconds=30)), as_of=AS_OF)
    assert fresh.status == DataQualityStatus.VERIFIED

    # Stale (> 60s) rejected for snapshot execution
    stale = check_snapshot_freshness(_sample_quote(quote_ts=AS_OF - timedelta(seconds=90)), as_of=AS_OF)
    assert stale.is_rejected
    assert RejectionReason.STALE_QUOTE in stale.reasons

    # Missing timestamp -> DEGRADED
    no_ts = check_snapshot_freshness(_sample_quote(quote_ts=None), as_of=AS_OF)
    assert no_ts.status == DataQualityStatus.DEGRADED

    # Quality classifier: 1x..5x staleness -> DEGRADED, >5x -> REJECTED
    q_120s = classify_quote_quality(_sample_quote(quote_ts=AS_OF - timedelta(seconds=120)), as_of=AS_OF)
    assert q_120s.status == DataQualityStatus.DEGRADED

    q_400s = classify_quote_quality(_sample_quote(quote_ts=AS_OF - timedelta(seconds=400)), as_of=AS_OF)
    assert q_400s.status == DataQualityStatus.REJECTED
    assert RejectionReason.STALE_QUOTE in q_400s.reasons

    # Missing size -> DEGRADED
    q_no_size = classify_quote_quality(_sample_quote(bid_size=None), as_of=AS_OF)
    assert q_no_size.status == DataQualityStatus.DEGRADED


def test_missing_data_table_row_5_missing_earnings_or_unknown_timing() -> None:
    assert check_earnings_event(None).reasons == (RejectionReason.MISSING_EARNINGS_DATE_OR_TIMING,)
    missing_date = EarningsEvent("XYZ", Market.US, earnings_date=None, timing=EarningsTiming.AMC)
    assert check_earnings_event(missing_date).is_rejected

    unknown_timing = EarningsEvent("XYZ", Market.US, earnings_date=date(2026, 5, 5), timing=EarningsTiming.UNKNOWN)
    assert check_earnings_event(unknown_timing).is_rejected

    valid = EarningsEvent("XYZ", Market.US, earnings_date=date(2026, 5, 5), timing=EarningsTiming.AMC, source="yfinance")
    assert valid.timing == EarningsTiming.AMC
    assert not check_earnings_event(valid).is_rejected


def test_missing_data_table_row_6_missing_contract_multiplier() -> None:
    bad_contract = _sample_contract(multiplier=None)
    res = check_contract_multiplier(bad_contract)
    assert res.is_rejected
    assert RejectionReason.MISSING_MULTIPLIER in res.reasons


def test_missing_data_table_row_7_incomplete_option_chain() -> None:
    incomplete = ChainSnapshot(
        underlying="XYZ",
        market=Market.US,
        spot=140.0,
        snapshot_ts=AS_OF,
        quotes=(_sample_quote(),),
        is_complete=False,
    )
    res = check_chain_complete(incomplete)
    assert res.is_rejected
    assert RejectionReason.INCOMPLETE_OPTION_CHAIN in res.reasons

    empty = ChainSnapshot(
        underlying="XYZ",
        market=Market.US,
        spot=140.0,
        snapshot_ts=AS_OF,
        quotes=(),
        is_complete=True,
    )
    assert check_chain_complete(empty).is_rejected


def test_quality_status_precedence_and_rejection_tracker() -> None:
    assert (
        combine_quality_statuses([DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE])
        == DataQualityStatus.INDICATIVE
    )
    assert (
        combine_quality_statuses([DataQualityStatus.INDICATIVE, DataQualityStatus.DEGRADED])
        == DataQualityStatus.DEGRADED
    )

    tracker = RejectionTracker()
    tracker.record_accepted()
    tracker.record_accepted()
    tracker.record_rejected([RejectionReason.STALE_QUOTE])
    tracker.record_rejected([RejectionReason.MISSING_IV])

    assert tracker.total_count == 4
    assert tracker.rejection_rate == pytest.approx(0.5)
    assert tracker.counts_by_reason() == {"missing_iv": 1, "stale_quote": 1}

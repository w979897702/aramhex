from copy import deepcopy

from lolhex.data.playstyles import HeroPlaystyles, PlaystyleBuild, ItemEntry
from lolhex.liveclient import LiveSnapshot
from lolhex.match_session import MatchSession


def sample(*items, dead=False, gold=380):
    return LiveSnapshot("Teemo", 55, gold, 5, dead, items, "ARAM")


def test_purchase_baseline_undo_and_duplicates():
    session = MatchSession()

    def observed(*items):
        return session.update(session.session_id, sample(*items, gold=299), {}).purchased_after_first_offer

    assert not observed(3070, 1001)
    session.first_offer_closed()
    assert not observed(1001, 3070) and not observed(1001, 3070)
    assert not observed(3070, 1001, 2003)
    assert not observed(3070, 1001)
    assert not observed(3070, 1001, 3070)
    assert observed(3070, 1001, 3070)


def test_missing_baseline_disconnect_and_stale_session():
    s = MatchSession()
    s.first_offer_closed()
    for value in (sample(3070), sample(3070, 1001), None, sample(3070, 1001), sample(3070, 1001)):
        result = s.update(s.session_id, value, {})
        assert not result.purchased_after_first_offer
    assert deepcopy(result) is result
    other = MatchSession()
    assert other.update(s.session_id, sample(3003), {}) == other.snapshot
    assert not other.snapshot.live_connected and not other.snapshot.owned_items


def test_death_edges_and_disconnection():
    s = MatchSession()
    assert [s.update(s.session_id, sample(dead=d), {}).death_event_seq
            for d in (False, True, True, False, True)] == [0, 1, 1, 1, 2]
    assert not s.update(s.session_id, None, {}).live_connected
    assert s.update(s.session_id, sample(dead=True), {}).death_event_seq == 2


def test_drop_one_sample_does_not_clear_inventory_or_revive():
    s = MatchSession()
    s.update(s.session_id, sample(), {})
    s.update(s.session_id, sample(3070, dead=True), {})
    lost = s.update(s.session_id, None, {})
    assert lost.is_dead and lost.owned_items == (3070,)
    assert s.update(s.session_id, sample(3070, dead=True), {}).death_event_seq == 1
    s.update(s.session_id, None, {})
    expired = s.update(s.session_id, None, {})
    assert not expired.owned_items and not expired.is_dead


def test_first_purchase_waits_for_budget_or_build():
    build = PlaystyleBuild("ap", "法师", starter=(ItemEntry(3070, "泪"),), core=(ItemEntry(3003, "大天使"),))
    styles = HeroPlaystyles("17", "teemo", "ap", (build,))
    for iid, gold, ready in [(2003, 450, False), (1001, 300, False), (1001, 299, True),
                             (2003, None, True), (3070, 550, True), (3003, 800, True)]:
        s = MatchSession()
        s.update(s.session_id, sample(), {})
        s.first_offer_closed()
        for _ in range(2):
            snap = s.update(s.session_id, sample(iid, gold=gold), {}, styles)
        assert snap.purchased_after_first_offer is ready


def test_confirm_style_and_legendary():
    s = MatchSession()

    def build(key, iid):
        items = (ItemEntry(iid, key, price=3000),)
        return PlaystyleBuild(key, key, items=items, core=items)

    styles = HeroPlaystyles("17", "teemo", "ad", (build("ad", 3036), build("ap", 3003)))
    meta = {"3020": {"total": 2200}, "3070": {"total": 400}}

    def update(key):
        return s.update(s.session_id, sample(3020, 3070, 3003), meta, styles, key)

    assert update("ad").first_legendary == 3003 and s.snapshot.suggested_style is None
    assert update("ad").suggested_style == "ap"
    assert update("ap").suggested_style is None


def test_first_legendary_latches_until_sold_or_undone():
    session = MatchSession()
    meta = {str(iid): {"total": 2900} for iid in (3003, 3036, 3084)}

    def observe(*items):
        return session.update(session.session_id, sample(*items), meta).first_legendary

    assert observe(3070) is None
    assert observe(3003) == 3003
    assert observe(3036, 3003) == 3003
    assert observe(3084, 3036, 3040) == 3040
    assert session.update(session.session_id, None, {}).first_legendary == 3040
    assert observe(3036, 3040, 3084) == 3040
    assert observe(3084, 3036) == 3084
    assert observe(3036, 3084) == 3084
    assert observe(3036) == 3036
    assert observe(3070) is None
    assert observe(3084, 3036) == 3084


def test_single_disconnect_preserves_purchase_baseline():
    s = MatchSession()
    s.update(s.session_id, sample(3070), {})
    s.first_offer_closed()
    s.update(s.session_id, None, {})
    for _ in range(2):
        s.update(s.session_id, sample(3070, 1001, gold=180), {})
    assert s.snapshot.purchased_after_first_offer

import pytest
from core.room_scope import CLOSED, OWNER_PRIVATE, WORKSHOP, meeting_scope, owner_private, still_within


def room(*ids, standing=()):
    return [{'id': i, **({'standing': 'workshop_agent'} if i in standing else {})} for i in ids]


@pytest.mark.parametrize('members,expected', [
    ([{'id': 'robert'}, {'id': 'mc'}, {'id': 'cos'}], True),
    ([{'id': 'robert'}, {'id': 'cos'}], True),
    ([{'id': 'robert'}, {'id': 'guest'}], False),
    ([], False), (None, False), ('robert', False), ([{'name': 'robert'}], False), (['robert'], False),
])
def test_owner_private(members, expected):
    assert owner_private(members) is expected
    assert meeting_scope(members) == ('owner_private' if expected else 'closed')


def test_principal_is_not_hardcoded():
    assert owner_private([{'id': 'ana'}, {'id': 'mc'}], principal='ana')
    assert not owner_private([{'id': 'robert'}], principal='ana')
    assert not owner_private([{'id': 'mc'}], principal='')


BOTH = ('claude-code', 'codex')
THREE = ('claude-code', 'codex', 'grok-build')


@pytest.mark.parametrize('members,expected', [
    (room('robert', 'mc', 'cos'), OWNER_PRIVATE),
    (room('robert', 'mc', 'cos', 'claude-code', standing=BOTH), WORKSHOP),
    (room('robert', 'mc', 'cos', *BOTH, standing=BOTH), WORKSHOP),
    (room('robert', 'mc', 'codex', standing=BOTH), WORKSHOP),
    (room('robert', 'mc', 'cos', *BOTH, standing=('codex',)), CLOSED),              # one of them not vouched for
    (room('robert', 'mc', 'cos', 'codex'), CLOSED),                                 # the name alone
    (room('robert', 'mc', 'codex', 'guest', standing=BOTH), CLOSED),
    (room('robert', 'mc', 'guest', standing=('guest',)), CLOSED),                   # a mark on anyone else opens nothing
    (room('robert', 'codex-manual', standing=('codex-manual',)), CLOSED),
    (room(*BOTH, standing=BOTH), CLOSED),
    ([{'id': 'robert'}, {'id': 'codex', 'standing': True}], CLOSED),
    ([{'id': 'robert'}, 'codex'], CLOSED),
])
def test_a_workshop_meeting_needs_every_other_member_vouched_for(members, expected):
    assert meeting_scope(members) == expected
    assert owner_private(members) is (expected == OWNER_PRIVATE)                    # what it means is unchanged


def test_grok_build_opens_workshop_only_when_vouched_for():
    assert meeting_scope(room('robert', 'mc', 'grok-build', standing=THREE)) == WORKSHOP
    assert meeting_scope(room('robert', 'mc', 'grok-build')) == CLOSED
    assert meeting_scope(room('robert', 'mc', 'cos', *THREE, standing=THREE)) == WORKSHOP
    assert meeting_scope(room('robert', 'mc', 'cos', *THREE, standing=BOTH)) == CLOSED


def test_a_turn_goes_on_only_in_front_of_the_owners_own_team():
    private, workshop, closed = room('robert', 'mc'), room('robert', 'mc', 'codex', standing=BOTH), room('robert', 'x')
    assert [still_within(OWNER_PRIVATE, m) for m in (private, workshop, closed)] == [True, True, False]
    assert [still_within(WORKSHOP, m) for m in (private, workshop, closed)] == [True, True, False]
    assert not any(still_within(CLOSED, m) for m in (private, workshop, closed))

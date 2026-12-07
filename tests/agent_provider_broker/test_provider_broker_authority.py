"""Pure request/authority refusal checks; no database/provider calls."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import json

import pytest

from core.canonical_json import canonical_bytes
from core.mc_delegation_dispatcher.paid_invocation import (
    CAPABILITY, SCHEMA, PaidInvocationAuthority, approved_request)
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import GrantDefinition, GrantStore, CapabilityRule
from core.minimoi_actions.receipts import ReceiptStore
from services.agent_provider_broker.profile import Profile


def profile():
    return Profile('synthetic', 'test-model', 'test-evidence', 'a'*64,
        datetime.now(timezone.utc)+timedelta(minutes=10), 200000, 10000, '3', '15')


def document(p):
    return {'schema':SCHEMA, 'profile_digest':p.fingerprint,
        'request':{'model':p.model, 'max_tokens':10,
                   'messages':[{'role':'user', 'content':'Synthetic research'}]}}


def test_exact_approved_request():
    p=profile();doc=document(p)
    assert approved_request(canonical_bytes(doc).decode(),p).arguments==doc
    with pytest.raises(ActionContractError,match='not_canonical'):
        approved_request(json.dumps(doc),p)


@pytest.mark.parametrize('change',['profile','extra','schema','duplicate'])
def test_approval_substitution_refused(change):
    p=profile();doc=document(p)
    if change=='profile':doc['profile_digest']='sha256:'+'b'*64
    elif change=='extra':doc['approved']=True
    elif change=='schema':doc['schema']='unapproved'
    raw=canonical_bytes(doc).decode()
    if change=='duplicate':raw=raw[:-1]+',"schema":"duplicate"}'
    with pytest.raises(ActionContractError):approved_request(raw,p)


def test_no_duck_typed_dispatcher():
    with pytest.raises(ActionContractError):PaidInvocationAuthority(object(),profile())


def test_paid_ordinary_grant_api_remains_closed_before_db_access():
    p=profile();request=approved_request(canonical_bytes(document(p)).decode(),p)
    grant=GrantDefinition(str(uuid4()),'owner','dev','card',('owner-approval',),('broker',),SCHEMA,
        CAPABILITY,1,(request.arguments_sha256,),1,p.expires_at,work_id='card',
        proposal_id=str(uuid4()),approved_operation_id=str(uuid4()),approval_expires_at=p.expires_at)
    store=GrantStore({CAPABILITY:CapabilityRule(1,True,False)})
    with pytest.raises(ActionContractError,match='spend_not_supported'):store.issue(None,grant)
    with pytest.raises(ActionContractError,match='authority_required'):store.issue_paid(None,grant,authority=True)
    with pytest.raises(ActionContractError,match='authority_required'):
        ReceiptStore._authorize(None,('owner','dev',str(uuid4())),lambda:True)

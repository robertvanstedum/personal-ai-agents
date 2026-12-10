"""Bounded retained-conversation retrieval. References are selectors, never authority."""
import base64
import hashlib
import json
import re
import time

MAX_OUTPUT = 16384
MAX_WORK = 4 * 1024 * 1024
CID = re.compile(r'c-[0-9a-f]{12}')

# Words a query may carry that say nothing about the conversation sought ("find our earlier conversation about ...").
STOP = frozenset("a an and are as at be by did do earlier find for from had has have i in is it its me my of on or our "
                 "the this that to us was we were what when where which who with you your conversation conversations "
                 "chat chats talk talked about".split())

class Unavailable(ValueError):
    pass


def terms(query):
    """The words a note must all hold, in any order and case (#881: a whole-phrase match found nothing on staging)."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOP]
    return list(dict.fromkeys(words)) or [query.lower()]


def ordered(convs, current):
    """The current conversation first, then newest first by creation time (fixed, so a continuation keeps its place),
    then by reference. Until #881 the order was the reference alone, so recent chats sat past the scan limit."""
    rest = sorted((c for c in convs if c['id'] != current), key=lambda c: c['id'])
    rest.sort(key=lambda c: c.get('created_at') if isinstance(c.get('created_at'), str) else '', reverse=True)
    return [c for c in convs if c['id'] == current] + rest


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def token(value):
    return base64.urlsafe_b64encode(packed(value)).decode().rstrip('=')


def request(args):
    action = args.get('action')
    allowed = {'action', 'continuation', 'limit'} | ({'query'} if action == 'find' else {'conversation_ref'})
    if action not in ('find', 'open') or set(args) - allowed:
        raise Unavailable('recall_arguments_invalid')
    if action == 'find':
        if not isinstance(args.get('query'), str) or not 1 <= len(args['query']) <= 200:
            raise Unavailable('recall_arguments_invalid')
    elif not CID.fullmatch(args.get('conversation_ref', '')):
        raise Unavailable('recall_arguments_invalid')
    signature = hashlib.sha256(packed({k:args[k] for k in ('action','query','conversation_ref') if k in args})).hexdigest()
    cur = None
    if 'continuation' in args:
        try:
            value = args['continuation']
            if not isinstance(value,str) or len(value)>2048: raise ValueError()
            cur = json.loads(base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)))
            if set(cur) != {'s','c','b','h','n','p'} or cur['s'] != signature or not CID.fullmatch(cur['c']): raise ValueError()
            if any(type(cur[k]) is not int or cur[k]<0 for k in ('b','n','p')): raise ValueError()
            if not re.fullmatch('[0-9a-f]{64}',cur['h']): raise ValueError()
            if action=='open' and cur['c']!=args['conversation_ref']: raise ValueError()
        except (ValueError,TypeError,KeyError):
            raise Unavailable('recall_cursor_invalid') from None
    return signature, cur


def read(source, args, *, current_conversation, request_id, clock=time.monotonic):
    signature, cur = request(args)
    deadline = clock()+2
    source.begin(deadline)
    source.current(current_conversation,request_id)
    convs = ordered(source.conversations(), current_conversation)
    result={'source':'retained_mc_portal_notes','untrusted_data':True,'complete_native_history':False,
            'excluded':['archived','legacy','other_scopes','off_record','attachments','Rooms','CoS'],
            'items':[], 'complete':True, 'continuation':None, 'skipped_oversized':0,
            'conversations_listed':len(convs), 'partial_because':[]}
    skipped=dict(getattr(source,'skipped',None) or {})
    if skipped:
        # Conversation files the listing could not use (too large, unreadable, invalid): left out and said, never fatal.
        result['skipped_unreadable']=skipped
    if args['action']=='find':
        return find(source,args,signature,cur,convs,result,current_conversation,request_id,clock,deadline)
    convs=[c for c in convs if c['id']==args['conversation_ref']]
    if not convs: raise Unavailable('recall_conversation_not_found')
    used=0
    def continuation(c,b,h,n,p):
        return token(dict(s=signature,c=c,b=b,h=h,n=n,p=p))
    for conv in convs:
        if clock()>=deadline: raise Unavailable('recall_deadline')
        cid=conv['id']; prior=cur if cur and cur['c']==cid else None
        snap=source.snapshot(conv,current_conversation,request_id,prior['b'] if prior else None,MAX_WORK-used)
        if snap is None: raise Unavailable('recall_snapshot_too_large')
        rows,boundary=snap
        if rows is None:
            result['partial_because'].append('work_limit')
            result.update(complete=False,continuation=continuation(cid,boundary,'0'*64,0,0));break
        digest=hashlib.sha256(packed(rows)).hexdigest()
        if prior and prior['h']!='0'*64 and prior['h']!=digest: raise Unavailable('recall_source_changed')
        used+=sum(len(r['text'].encode()) for r in rows)
        n,p=(prior['n'],prior['p']) if prior else (0,0)
        if n>len(rows) or (n==len(rows) and p): raise Unavailable('recall_cursor_invalid')
        if used>MAX_WORK:
            result['partial_because'].append('work_limit')
            result.update(complete=False,continuation=continuation(cid,boundary,digest,n,p));break
        while n<len(rows):
            if clock()>=deadline: raise Unavailable('recall_deadline')
            row=rows[n];value=row['text']
            if p>len(value): raise Unavailable('recall_cursor_invalid')
            text=value[p:p+1500];start=p;following=(n,p+len(text)) if p+len(text)<len(value) else (n+1,0)
            item={k:row[k] for k in ('id','author_kind','who','created_at')}
            item.update(conversation_ref=cid,text=text,character_offset=start,
                        note_characters=len(value),partial_note=(len(text)!=len(value)),
                        snapshot_sha256=digest,boundary_note_id=boundary,segment_end=start+len(text))
            candidate={**result,'items':result['items']+[item], 'complete':False,
                       'continuation':continuation(cid,boundary,digest,*following)}
            if len(packed(candidate))>MAX_OUTPUT or len(result['items'])>=args.get('limit',10):
                result['partial_because'].append('item_limit')
                result.update(complete=False,continuation=continuation(cid,boundary,digest,n,p));source.recheck();return finish(result)
            result['items'].append(item);n,p=following
        cur=None
    source.recheck()
    return finish(result)


def find(source, args, signature, cur, convs, result, current, request_id, clock, deadline):
    """Every eligible conversation in one search (the owner's decision, 9 Dec, #881: "Yes, search all"). Hits are notes
    holding every query word, the current conversation's first, then newest first; one item per note. A continuation
    is a count of hits already given under a fixed note boundary and the same set of conversations."""
    words=terms(args['query']); anchor=max(words,key=len); limit=args.get('limit',5)
    result.update(match={'rule':'every word, any order, any case','words':words},conversations_searched=len(convs))
    scope=hashlib.sha256(packed(sorted(c['id'] for c in convs))).hexdigest()
    offset,boundary=0,None
    if cur:
        if cur['p'] or cur['c']!=current: raise Unavailable('recall_cursor_invalid')
        if cur['h']!=scope: raise Unavailable('recall_source_changed')
        offset,boundary=cur['n'],cur['b']
    if clock()>=deadline: raise Unavailable('recall_deadline')
    hits,boundary,foreign=source.search(convs,words,current,request_id,boundary,offset,limit+1,anchor=anchor)
    if foreign:
        # Conversations holding another owner's notes are never read (as in open); said, so partial is explained.
        result['skipped_foreign_owner']=foreign;result['partial_because'].append('skipped_foreign_owner')
    given=0
    for row in hits[:limit]:
        if clock()>=deadline: raise Unavailable('recall_deadline')
        value=row['text']
        if not isinstance(value,str) or row.get('author_kind') not in ('owner','agent','platform'):
            raise Unavailable('recall_rows_invalid')
        if 'match_offset' in row:                     # the portal source sends only the excerpt, cut in the query
            text,start,first,chars=value[:320],row['match_offset'],row['character_offset'],row['note_characters']
        else:
            match=re.search(re.escape(anchor),value,re.IGNORECASE)
            start=match.start() if match else 0
            first=max(0,start-60);text=value[first:first+320];chars=len(value)
        item={k:row[k] for k in ('id','author_kind','who','created_at','conversation_ref')}
        item.update(text=text,character_offset=first,match_offset=start,note_characters=chars,
                    partial_note=(len(text)!=chars),boundary_note_id=boundary)
        if len(packed({**result,'items':result['items']+[item]}))>MAX_OUTPUT-512:
            break
        result['items'].append(item);given+=1
    more=len(hits)>given
    result['hits_more']=more
    if more:
        result['partial_because'].append('item_limit')
        result.update(complete=False,continuation=token(dict(s=signature,c=current,b=boundary,h=scope,n=offset+given,p=0)))
    source.recheck()
    return finish(result)


def finish(result):
    """Every reason a result is partial, said once, so "partial" is never left for MC to guess (#881)."""
    if result['skipped_oversized']:result['partial_because'].append('skipped_oversized')
    if result.get('skipped_unreadable'):result['partial_because'].append('skipped_unreadable')
    if result['partial_because']:result['complete']=False
    result['partial_because']=list(dict.fromkeys(result['partial_because']))
    return result

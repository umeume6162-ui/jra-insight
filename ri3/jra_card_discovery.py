"""Discover official racecard links, never synthesize meeting/race URL codes."""
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit, parse_qs
from lxml import html

from jra_prerace import TZ, card_identity
from jra_intake import canonical
from jra_source import retrieve_document

MENU="https://www.jra.go.jp/keiba/"
ENDPOINT="https://www.jra.go.jp/JRADB/accessD.html"
# Public racecard menu form action documented from JRA's UI.
# https://doanythings0.blogspot.com/2020/02/jrawebpython1.html
# Not a guessed meeting checksum; validate the actual returned index.
MENU_ACTION="pw01dli00/F3"
ACTION=re.compile(r"(?:javascript:\s*)?(?:return\s+)?doAction\(\s*['\"]/JRADB/accessD\.html['\"]\s*,\s*['\"](pw01d(?:li|rl|de)[0-9]+/[A-Fa-f0-9]{2})['\"]\s*\)\s*;?(?:\s*return\s+false\s*;?)?")
NAV=re.compile(r"pw01d(?:li|rl)[0-9]+/[A-Fa-f0-9]{2}")


def menu_placeholder(document):
    root=html.fromstring(document)
    return any("".join(a.text_content().split())=="出馬表"
               and urlsplit(urljoin(MENU,a.get("href",""))).netloc=="www.jra.go.jp"
               and a.get("href","").endswith("#")
               for a in root.xpath("//a"))


def links(document, page_url):
    root=html.fromstring(document)
    navigation=set()
    cards={}
    for anchor in root.xpath("//a"):
        href=anchor.get("href","")
        actions={m[1] for attr in (anchor.get("onclick") or "",href)
                 if (m:=ACTION.fullmatch(attr.strip()))}
        for code in actions:
            if NAV.fullmatch(code):
                navigation.add(code)
            elif code.startswith("pw01dde"):
                # A form-action-only card is not a verified GET URL. Hold rather
                # than manufacture a URL. The actual published href is required.
                pass
        if not href or href.startswith("#"):
            continue
        url=urljoin(page_url,href)
        p=urlsplit(url)
        if p.scheme!="https" or p.netloc!="www.jra.go.jp" or p.path!="/JRADB/accessD.html" or p.fragment:
            continue
        query=parse_qs(p.query,keep_blank_values=True)
        if set(query)!={"CNAME"} or len(query["CNAME"])!=1:
            continue
        code=query["CNAME"][0]
        if NAV.fullmatch(code):
            navigation.add(code)
        elif code.startswith("pw01dde"):
            key=card_identity(url)
            # Two legitimate presentation routes may point at same race.
            # Stable selection, not a count of independent races.
            cards[key]=min(url,cards.get(key,url))
    return navigation,cards


def discover(*, clock=None, include_today=False):
    clock=clock or (lambda:datetime.now(TZ))
    today=clock().date()
    cache={}
    menu=retrieve_document(MENU,_robots_cache=cache)
    queue,cards=links(menu,MENU)
    if not queue and not cards:
        if not menu_placeholder(menu):
            raise RuntimeError("RI3_CARD_NAVIGATION_UNRECOGNIZED")
        queue={MENU_ACTION}
        print(canonical({"status":"RI3_CARD_PUBLIC_MENU_FORM_ROUTE","writes":0}),flush=True)
    visited=set()
    while queue:
        if len(visited)>=12:
            raise RuntimeError("RI3_CARD_NAVIGATION_BUDGET")
        code=min(queue)
        queue.remove(code)
        if code in visited:
            continue
        visited.add(code)
        doc=retrieve_document(ENDPOINT,result_list_code=code,_robots_cache=cache)
        next_codes,next_cards=links(doc,ENDPOINT)
        queue.update(next_codes-visited)
        for key,url in next_cards.items():
            cards[key]=min(url,cards.get(key,url))
    # Recheck JST date after navigation: a midnight crossing must not return stale cards.
    today=clock().date()
    first=today if include_today else today+timedelta(days=1)
    eligible={key:url for key,url in cards.items()
              if first.isoformat()<=key[:10]<=(today+timedelta(days=4)).isoformat()}
    print(canonical({"status":"RI3_CARD_DISCOVERY","navigation_pages":len(visited),
                     "published_card_keys":len(cards),"eligible_future_keys":len(eligible),
                     "eligible_dates":sorted({key[:10] for key in eligible}),
                     "writes":0}),flush=True)
    if not cards:
        raise RuntimeError("RI3_CARD_INDEX_NO_RECOGNIZED_CARDS")
    return eligible


def self_test():
    sample='''<a onclick="return doAction('/JRADB/accessD.html', 'pw01dli00/AA');">出馬表</a>
    <a href="/JRADB/accessD.html?CNAME=pw01drl01062026050320261212/BB">開催</a>
    <a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>
    <a href="https://evil.test/JRADB/accessD.html?CNAME=pw01dli00/AA">bad</a>'''
    nav,cards=links(sample,MENU)
    assert nav=={"pw01dli00/AA","pw01drl01062026050320261212/BB"}
    assert set(cards)=={"2026-12-12-NAKAYAMA-12"}
    assert links('<a onclick="evil()">出馬表</a>',MENU)==(set(),{})
    from unittest.mock import patch
    with patch(__name__+".retrieve_document",side_effect=[sample,
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>',
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>']):
        assert set(discover(clock=lambda:datetime(2026,12,11,20,tzinfo=TZ)))=={"2026-12-12-NAKAYAMA-12"}
    placeholder='<a href="#"><span>出馬表</span></a>'
    assert menu_placeholder(placeholder)
    assert not menu_placeholder('<a href="#">別メニュー</a>')
    with patch(__name__+".retrieve_document",side_effect=[placeholder,
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>']) as get:
        assert set(discover(clock=lambda:datetime(2026,12,11,20,tzinfo=TZ)))=={"2026-12-12-NAKAYAMA-12"}
        assert get.call_args_list[1].kwargs["result_list_code"]==MENU_ACTION
    # Navigation crossing midnight must exclude the newly current date.
    ticks=iter([datetime(2026,12,11,23,59,tzinfo=TZ),
                datetime(2026,12,12,0,0,tzinfo=TZ)])
    with patch(__name__+".retrieve_document",side_effect=[placeholder,
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>']):
        assert discover(clock=lambda:next(ticks))=={}
    # Same-day discovery is opt-in only; discovery never proves prerace timing.
    with patch(__name__+".retrieve_document",side_effect=[placeholder,
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>']):
        assert set(discover(clock=lambda:datetime(2026,12,12,9,tzinfo=TZ),
                            include_today=True))=={"2026-12-12-NAKAYAMA-12"}
    with patch(__name__+".retrieve_document",side_effect=[placeholder,
             '<a href="/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D">12R</a>']):
        assert discover(clock=lambda:datetime(2026,12,13,9,tzinfo=TZ),
                        include_today=True)=={}
    print("RI3_CARD_DISCOVERY_SELF_TEST_OK")


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","probe"])
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        discover()

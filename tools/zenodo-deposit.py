#!/usr/bin/env python3
"""Mint a DOI for each published NPSI document on Zenodo, and write the DOIs back.

    python3 tools/zenodo-deposit.py --dry-run            # show the metadata each deposit would carry; no network
    python3 tools/zenodo-deposit.py --deposit [--only wp11 sb10]   # create, upload the PDF, PUBLISH (permanent)
    python3 tools/zenodo-deposit.py --write-back         # put minted DOIs on the pages, the registry and CITATION.cff

Why: a DOI is what makes a working paper citable and indexed. Zenodo (CERN) mints
DataCite DOIs for free, serves the PDF forever, and feeds OpenAlex, Google Scholar
and the citation graph. Until this runs, no scholarly index holds an NPSI record.

Token: set ZENODO_TOKEN (a personal access token with deposit:write and
deposit:actions, from https://zenodo.org/account/settings/applications/). The
tool never prints it. Publishing is irreversible: a published Zenodo record and
its DOI cannot be deleted, only versioned. --deposit therefore refuses to run
without --i-understand-this-is-permanent.

Mapping (registry.json + each page's citation_* meta):
  title ........ "Title: subtitle" as the page carries it
  creators ..... James, Jesse · North Pacific Strategy Initiative (+ ORCID if ZENODO_ORCID is set)
  type ......... publication / workingpaper for the WP line, report for TB, BN, SB and PL
  date ......... the registry's released date (a month-only release is dated the 1st, noted in the description)
  description .. the page's meta description, then the serial/accession, version and page URL
  license ...... cc-by-4.0 (the imprint's text licence); keywords from citation_keywords
  related ...... isIdenticalTo the page URL; isPreviousVersionOf / isNewVersionOf across a supersession
  version ...... the registry's version
Records are written to tools/zenodo-manifest.json {folder: {doi, record, concept_doi, deposited}}.
"""
import argparse, html, json, os, re, sys, time, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = os.path.join(ROOT, 'registry.json')
MANIFEST = os.path.join(ROOT, 'tools', 'zenodo-manifest.json')
SITE = 'https://npsi.ca'
LINE_NAME = {'WP': 'Working Paper', 'TB': 'Technical Briefing', 'BN': 'Briefing Note',
             'SB': 'Special Briefing', 'PL': 'The Pacific Ledger'}


def meta(page, name):
    m = re.search(r'<meta name="%s" content="([^"]*)"' % re.escape(name), page)
    return html.unescape(m.group(1)) if m else ''


def build(doc, orcid=None):
    folder = doc['folder']
    page = open(os.path.join(ROOT, folder, 'index.html'), encoding='utf-8').read()
    title = meta(page, 'citation_title') or doc['title']
    # keep the record title short: a subtitle rides along only when it is a true subtitle,
    # not a sentence-long deck (those stay in the description, which carries the page's own copy)
    title = doc['title']
    if doc.get('subtitle') and len(doc['subtitle']) <= 90:
        title = f"{title}: {doc['subtitle']}"
    ident = doc.get('serial') or doc.get('accession') or ''
    released = doc.get('released') or ''
    date_note = ''
    if re.fullmatch(r'\d{4}-\d{2}', released):
        released, date_note = released + '-01', f' Released in {doc["released"][:4]}-{doc["released"][5:7]}; the day is nominal.'
    desc = meta(page, 'description') or doc['title']
    line = LINE_NAME.get(doc.get('line'), 'Document')
    number = doc.get('number')
    desc_html = (f"<p>{html.escape(desc)}</p>\n"
                 f"<p>North Pacific Strategy Initiative {line}"
                 f"{' No. ' + str(number) if number else ''}"
                 f"{' · ' + ident if ident else ''}"
                 f"{' · ' + doc['version'] if doc.get('version') else ''}."
                 f" Canonical page: <a href=\"{SITE}{doc['url']}\">{SITE}{doc['url']}</a>."
                 f" Text licence CC BY 4.0; the imprint and wordmark are not licensed.{html.escape(date_note)}</p>")
    keywords = [k.strip() for k in meta(page, 'citation_keywords').split(';') if k.strip()][:20]
    creator = {'name': 'James, Jesse', 'affiliation': 'North Pacific Strategy Initiative'}
    if orcid:
        creator['orcid'] = orcid
    related = [{'identifier': SITE + doc['url'], 'relation': 'isIdenticalTo', 'resource_type': 'publication-other'}]
    if doc.get('superseded_by'):
        related.append({'identifier': SITE + '/' + doc['superseded_by'] + '/', 'relation': 'isPreviousVersionOf'})
    if doc.get('supersedes'):
        related.append({'identifier': SITE + '/' + doc['supersedes'] + '/', 'relation': 'isNewVersionOf'})
    md = {
        'upload_type': 'publication',
        'publication_type': 'workingpaper' if doc.get('line') == 'WP' else 'report',
        'title': title,
        'creators': [creator],
        'description': desc_html,
        'publication_date': released,
        'access_right': 'open',
        'license': 'cc-by-4.0',
        'keywords': keywords,
        'related_identifiers': related,
        'language': 'eng',
        'notes': f'Imprint identifier {ident}. Numbering is the editor\'s; serials are assigned at publication.' if ident else '',
    }
    if doc.get('version'):
        md['version'] = doc['version']
    pdf = os.path.join(ROOT, doc['pdf'].lstrip('/'))
    return {'metadata': md}, pdf


def api(method, url, token, data=None, headers=None, raw=None):
    h = {'Authorization': f'Bearer {token}'}
    if headers:
        h.update(headers)
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    if data is not None:
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def deposit(doc, token, base, orcid, manifest):
    folder = doc['folder']
    if manifest.get(folder, {}).get('doi'):
        print(f'{folder}: already has {manifest[folder]["doi"]}, skipping')
        return
    payload, pdf = build(doc, orcid)
    st, dep = api('POST', f'{base}/api/deposit/depositions', token, data={})
    if st != 201:
        print(f'{folder}: create failed {st} {dep}', file=sys.stderr); return
    bucket = dep['links']['bucket']; dep_id = dep['id']
    with open(pdf, 'rb') as fh:
        st, up = api('PUT', f'{bucket}/{os.path.basename(pdf)}', token, raw=fh.read(),
                     headers={'Content-Type': 'application/octet-stream'})
    if st not in (200, 201):
        print(f'{folder}: upload failed {st} {up}', file=sys.stderr); return
    st, upd = api('PUT', f'{base}/api/deposit/depositions/{dep_id}', token, data=payload)
    if st != 200:
        print(f'{folder}: metadata rejected {st} {json.dumps(upd)[:400]}', file=sys.stderr); return
    st, pub = api('POST', f'{base}/api/deposit/depositions/{dep_id}/actions/publish', token)
    if st != 202:
        print(f'{folder}: publish failed {st} {json.dumps(pub)[:400]}', file=sys.stderr); return
    manifest[folder] = {'doi': pub['doi'], 'record': pub['links'].get('record_html') or pub['links'].get('html'),
                        'concept_doi': pub.get('conceptdoi'), 'deposited': time.strftime('%Y-%m-%d')}
    json.dump(manifest, open(MANIFEST, 'w'), indent=1, sort_keys=True)
    print(f'{folder}: {pub["doi"]}')
    time.sleep(2)


def write_back(reg, manifest):
    changed = 0
    for doc in reg['documents']:
        doi = manifest.get(doc['folder'], {}).get('doi')
        if not doi:
            continue
        p = os.path.join(ROOT, doc['folder'], 'index.html')
        s = open(p, encoding='utf-8').read(); o = s
        if 'name="citation_doi"' not in s:
            s = s.replace('<meta name="citation_title"', f'<meta name="citation_doi" content="{doi}">\n<meta name="citation_title"', 1)
        # the human cite line: append the DOI after the page URL, once
        s = re.sub(r'(Cite as.*?https://npsi\.ca' + re.escape(doc['url']) + r')(?!\s*·\s*https://doi\.org)',
                   r'\1 · https://doi.org/' + doi, s, count=1, flags=re.S)
        if s != o:
            open(p, 'w', encoding='utf-8').write(s); changed += 1
        doc['doi'] = doi
    json.dump(reg, open(REGISTRY, 'w'), indent=2, ensure_ascii=False)
    print(f'{changed} page(s) updated; registry carries doi fields. Run python3 tools/registry.py --all and the gate, then update CITATION.cff and llms-full.txt by hand or tool.')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--deposit', action='store_true')
    ap.add_argument('--write-back', action='store_true')
    ap.add_argument('--only', nargs='*', default=None, help='folders to act on (default: all published)')
    ap.add_argument('--sandbox', action='store_true', help='use sandbox.zenodo.org (needs its own token)')
    ap.add_argument('--i-understand-this-is-permanent', action='store_true')
    a = ap.parse_args()
    reg = json.load(open(REGISTRY, encoding='utf-8'))
    docs = [d for d in reg['documents'] if d.get('status') in ('published', 'current', 'superseded') and d.get('pdf')]
    if a.only:
        docs = [d for d in docs if d['folder'] in a.only]
    manifest = json.load(open(MANIFEST)) if os.path.exists(MANIFEST) else {}
    orcid = os.environ.get('ZENODO_ORCID')
    if a.dry_run:
        for d in docs:
            payload, pdf = build(d, orcid)
            md = payload['metadata']
            print(f"\n{d['folder']}  {md['publication_type']}  {md['publication_date']}  {os.path.relpath(pdf, ROOT)} ({os.path.getsize(pdf)//1024} KB)")
            print(f"  title: {md['title']}")
            print(f"  keywords({len(md['keywords'])}): {', '.join(md['keywords'][:6])}{'…' if len(md['keywords'])>6 else ''}")
            print(f"  related: {[r['relation'] for r in md['related_identifiers']]}  version: {md.get('version')}")
            print(f"  description: {re.sub('<[^>]+>', '', md['description'])[:160]}…")
        print(f'\n{len(docs)} deposits would be created. Nothing was sent.')
        return 0
    if a.deposit:
        if not a.i_understand_this_is_permanent:
            print('Refusing: a published Zenodo record and its DOI are permanent. Re-run with --i-understand-this-is-permanent.', file=sys.stderr); return 2
        token = os.environ.get('ZENODO_TOKEN')
        if not token:
            print('ZENODO_TOKEN is not set.', file=sys.stderr); return 2
        base = 'https://sandbox.zenodo.org' if a.sandbox else 'https://zenodo.org'
        for d in docs:
            deposit(d, token, base, orcid, manifest)
        return 0
    if a.write_back:
        write_back(reg, manifest); return 0
    ap.print_help(); return 2


if __name__ == '__main__':
    sys.exit(main())

"""Publish the recent job listings in remote-sales-openings.md from SalesJobs.Now's public feeds."""
import base64
import datetime as dt
import email.utils
import html
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse as url
import urllib.request as http
import xml.etree.ElementTree as ET

SITE = 'https://salesjobs.now'
FILE = 'remote-sales-openings.md'
COUNTRIES = {'US': 'United States', 'GB': 'United Kingdom'}
WORK = {'sales-development': 'Sales development and inside sales',
        'account-executive': 'Account executives',
        'sales-engineering': 'Sales engineering and technical presales'}
PROJECTS = 'projects'
WEEK = dt.timedelta(days=7)


def fetch(route):
    with http.urlopen(SITE + route, timeout=55) as response:
        if url.urlsplit(response.url).netloc != url.urlsplit(SITE).netloc:
            raise ValueError('Unexpected feed redirect')
        return response.read()


def plain(value):
    clean = ' '.join(html.unescape(value or '').split()).replace(chr(8212), ', ')
    return re.sub(r'([\\*`_~\[\]<>|])', r'\\\1', clean)


def item_link(link, guid, country, kind):
    parts = url.urlsplit(link)
    if parts.netloc and (parts.scheme != 'https' or parts.netloc != 'salesjobs.now'):
        raise ValueError('Expected a SalesJobs.Now listing')
    match = re.fullmatch(r'/jobs/[a-z0-9-]+-([a-f0-9]{12})', parts.path)
    if not match or match[1] != guid:
        raise ValueError('Expected a link to this opening')
    query = url.urlencode(dict(utm_source='github', utm_medium='openings',
                                utm_campaign='remote_sales', utm_content=country.lower()+'_'+kind))
    return SITE + parts.path + '?' + query


def jobs(data, country, kind, now):
    root = ET.fromstring(data)
    if root.tag != 'source' or root.findtext('market') != country or root.findtext('roles') != kind:
        raise ValueError('Unexpected listing feed')
    built = email.utils.parsedate_to_datetime(root.findtext('lastBuildDate'))
    if now - built > dt.timedelta(days=1):
        raise ValueError('Old jobs feed')
    rows = []
    for row in root.findall('job'):
        stamp = email.utils.parsedate_to_datetime(row.findtext('date'))
        if not now - WEEK <= stamp <= now or row.findtext('talentpool') == 'yes':
            continue
        if row.findtext('remotetype') != 'Fully remote':
            continue
        title, company, salary = (plain(row.findtext(f)) for f in ('title', 'company', 'salary'))
        if not (title and company and salary):
            continue
        label = f'{title} at {company} ({salary})'
        href = item_link(row.findtext('url'), row.findtext('referencenumber'), country, kind)
        rows.append((stamp, label, href))
    return sorted(rows, key=lambda row: row[0], reverse=True)


def projects(data, country):
    for row in json.loads(data)['projects']:
        guid = row['id'].replace('-', '')[:12]
        href = item_link(row['href'], guid, country, PROJECTS)
        label = plain(row['title']) + ' at ' + plain(row['name'])
        yield label + ((' (' + plain(row['pay']) + ')') if row.get('pay') else ''), href


def render(read, now):
    lines = ['# Remote US and UK sales jobs with published pay', '',
             'Checked '+now.strftime('%d %B %Y')+' UTC by [SalesJobs.Now](https://salesjobs.now/?utm_source=github&utm_medium=openings&utm_campaign=remote_sales).',
             '', '[United States](#united-states) · [United Kingdom](#united-kingdom) · [Compare other markets](https://founden-bot.github.io/us-sales-jobs-ote-dataset-2027/europe-us-b2b-sales-jobs.html)',
             '', 'These employers listed pay for remote jobs posted in the past seven days. Check the territory and travel requirements in each listing. Some remote roles require you to live in a particular state or region. On-target earnings (OTE) include commission for hitting quota.', '']
    for country, name in COUNTRIES.items():
        lines.extend(['## '+name, ''])
        sections, seen = [], set()
        for kind, title in WORK.items():
            query = url.urlencode(dict(source='github', country=country.lower(), roles=kind, workplace='remote'))
            batch = jobs(read('/feeds/jobs.xml?'+query), country, kind, now)
            sections.append((title, batch))
        expert = list(projects(read('/api/expert-projects?country='+country), country))
        expert_paths = {href.split('?')[0] for _, href in expert}
        for title, batch in sections:
            rows = []
            for stamp, label, href in batch:
                key = href.split('?')[0]
                if key in seen or key in expert_paths or label.casefold() in seen:
                    continue
                seen.update([key, label.casefold()])
                rows.append('- '+stamp.strftime('%d %b')+' · ['+label+']('+href+')')
            if rows:
                lines += ['### '+title, ''] + rows + ['']
        if not seen:
            lines += ['The feed has no new jobs with published pay in these categories this week.', '']
        search = url.urlencode(dict(remote=1, country=country, sort='recent', utm_source='github',
                                    utm_medium='openings', utm_campaign='remote_sales', utm_content=country.lower()+'_all'))
        lines += ['[See all remote sales jobs in the '+name+']('+SITE+'/?'+search+'#live-roles)', '']
        if expert:
            lines += ['### Paid AI projects for sales professionals', '',
                      'These separate projects are listed for people in the '+name+'. Most involve reviewing AI answers or creating examples from your work. Check the project page for qualifications, rates and available hours.', '']
            for label, href in expert:
                lines.append('- ['+label+']('+href+')')
            lines.append('')
    return '\n'.join(lines)


def save(result):
    if '--publish' not in sys.argv:
        Path(FILE).write_text(result, encoding='utf-8')
        return
    endpoint = 'https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/'+FILE
    headers = {'Authorization': 'Bearer '+os.environ['GH_TOKEN'], 'Content-Type': 'application/json'}
    with http.urlopen(http.Request(endpoint, headers=headers), timeout=30) as resp:
        old = json.load(resp)
    if base64.b64decode(old['content']) == result.encode():
        return
    update = dict(sha=old['sha'], message='Refresh remote sales openings and paid projects',
                  content=base64.b64encode(result.encode()).decode())
    with http.urlopen(http.Request(endpoint, data=json.dumps(update).encode(), headers=headers, method='PUT'), timeout=30) as resp:
        print(json.load(resp)['commit']['sha'])


if __name__ == '__main__':
    save(render(fetch, dt.datetime.now(dt.timezone.utc)))

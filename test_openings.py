"""Contract checks for the public XML and project readers. All fixtures stay in this test."""
import datetime as dt
import json
import unittest
from urllib.parse import urlsplit
from update_openings import item_link, jobs, projects, render

NOW = dt.datetime(2026, 12, 29, tzinfo=dt.timezone.utc)
KEY = 'abc012def345'
ROLE = '/jobs/sales-engineer-' + KEY
DAY = 'Mon, 28 Dec 2026 15:00:00 GMT'
JOB = (f'<job><date>{DAY}</date><title>Solutions [Engineer]</title><company>Example</company>'
       f'<url>https://salesjobs.now{ROLE}?utm_source=old</url><referencenumber>{KEY}</referencenumber>'
       '<remotetype>Fully remote</remotetype><salary>$105,000 a year</salary></job>')
PROJECT = dict(id='abc012de-f345-488f-8023-b10abf02f928', title='Sales review',
               name='Example', pay='$50/hr', href=ROLE, apply='https://example.com/outside')


def feed(job=JOB, market='US', work='sales-engineering', day=DAY):
    return f'<source><market>{market}</market><roles>{work}</roles><lastBuildDate>{day}</lastBuildDate>{job}</source>'


class Publication(unittest.TestCase):
    def test_geo_and_recency(self):
        def read(data):
            return jobs(data, 'US', 'sales-engineering', NOW)
        for invalid in [feed(market='GB'), feed(work='account-executive'), feed(day=DAY.replace('28','20'))]:
            with self.assertRaises(ValueError):
                read(invalid)
        for invalid in [JOB.replace('28 Dec', '21 Dec'), JOB.replace('Fully remote', 'Hybrid'),
                        JOB.replace('salary','x'), JOB.replace('</job>', '<talentpool>yes</talentpool></job>')]:
            self.assertEqual(read(feed(invalid)), [])
        row = read(feed())[0]
        self.assertIn(r'\[Engineer\]', row[1])
        self.assertIn('$105,000', row[1])
        self.assertNotIn('old', row[2])
        self.assertIn('utm_content=us_sales-engineering', row[2])

    def test_listing_ids_and_destinations(self):
        for invalid in ['https://example.org'+ROLE, '//example.org'+ROLE, '/go/partner', ROLE+'a', ROLE+'/../go']:
            with self.assertRaises(ValueError):
                item_link(invalid, KEY, 'GB', 'projects')
        listing = list(projects(json.dumps({'projects':[PROJECT]}),'GB'))[0]
        self.assertEqual(urlsplit(listing[1]).netloc, 'salesjobs.now')
        self.assertIn('utm_content=gb_projects', listing[1])
        self.assertNotIn('outside', str(listing))

    def test_full_replacement(self):
        def read(route):
            from urllib.parse import parse_qs
            q = parse_qs(urlsplit(route).query)
            if 'roles' not in q:
                return json.dumps({'projects':[]})
            return feed(JOB+JOB if q['country']==['us'] else '', q['country'][0].upper(),q['roles'][0])
        content = render(read, NOW)
        self.assertEqual(content.count(ROLE), 1)
        self.assertIn('United Kingdom', content)
        self.assertNotIn('Paid AI projects', content)

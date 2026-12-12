import json
import unittest
from unittest.mock import patch

from client_dashboard import consultant, server


def row(company, income, topic, status='implemented'):
    return {
        'company_name': company, 'is_master_company': True, 'l5y_avg_income': income,
        'merged_topic': topic, 'status': status, 'merged_score': 4,
    }


ROWS = [
    row('Small Ltd.', 50, 'Clinical diagnosis assistant'),
    row('Edge Ltd.', 110, 'Quality inspection in manufacturing'),
    row('Large Ltd.', 111, 'Drug discovery models'),
    row('Client Ltd.', 900, 'Patient screening'),
    row('Quiet Ltd.', 95, None, None),
]


def handle(action, payload, key='test-key'):
    return consultant.handle(
        action, payload,
        load_rows=lambda source: ROWS,
        load_details=lambda source, keys: [],
        load_chunk=lambda source, record: '',
        group_of=server.initiative_group,
        key_of=server.company_key,
        setting={'GROQ_API_KEY': key}.get,
    )


REQUEST = {'source': 'jev', 'company': 'client limited', 'revenue': 100}


class ConsultantTests(unittest.TestCase):
    def setUp(self):
        consultant._advice_cache.clear()
        consultant._recent_calls.clear()

    def test_peers_stop_at_ten_percent_above_revenue_and_exclude_the_client(self):
        result = handle('peers', REQUEST)
        self.assertEqual({item['company'] for item in result['initiatives']}, {'Small Ltd.', 'Edge Ltd.'})
        self.assertEqual((result['peer_count'], result['active_peer_count']), (3, 2))
        self.assertEqual(result['close_peer_count'], 2)
        self.assertEqual(result['matched_company'], 'Client Ltd.')

    def test_areas_a_known_company_already_runs_come_after_fresh_ideas(self):
        extra = row('Another Ltd.', 60, 'Patient triage assistant')
        with patch.dict(globals(), {'ROWS': [*ROWS, extra]}):
            themes = handle('peers', REQUEST)['themes']
        clinical = next(item for item in themes if item['theme'] == 'Clinical care & diagnostics')
        self.assertTrue(clinical['already_active'])
        self.assertEqual(clinical['tier'], 'Build on your strength')
        self.assertNotEqual(themes[0]['theme'], 'Clinical care & diagnostics')

    def test_own_records_do_not_push_an_area_down_for_unknown_companies(self):
        extra = row('Another Ltd.', 60, 'Patient triage assistant')
        with patch.dict(globals(), {'ROWS': [*ROWS, extra]}):
            themes = handle('peers', {**REQUEST, 'company': 'Somebody New'})['themes']
        self.assertEqual(themes[0]['theme'], 'Clinical care & diagnostics')

    def test_negative_sentences_are_removed(self):
        text = 'AI can speed up reporting. You lag your peers. You have not adopted it.'
        self.assertEqual(consultant._positive(text, 500), 'AI can speed up reporting.')

    def test_model_is_never_told_the_client_has_nothing(self):
        analysis = handle('peers', {**REQUEST, 'company': 'Asian Hospital'})
        facts = consultant._facts(analysis, analysis['initiatives'])
        self.assertNotIn('client_strengths', facts)

    def test_company_in_the_database_gets_its_own_report(self):
        result = handle('peers', REQUEST)
        known = result['known']
        self.assertEqual(known['name'], 'Client Ltd.')
        self.assertEqual(known['initiative_count'], 1)
        self.assertEqual(known['stages']['implemented'], 1)
        self.assertEqual(known['report'], 'Annual report 2025-2026')
        self.assertIsNone(handle('peers', {**REQUEST, 'company': 'Not In Database'})['known'])

    def test_company_directory_lists_database_companies_with_revenue(self):
        result = handle('companies', {'source': 'jev'})
        self.assertIn({'name': 'Client Ltd.', 'revenue': 900}, result['companies'])
        with self.assertRaises(ValueError):
            handle('companies', {'source': 'x'})

    def test_invalid_revenue_is_rejected(self):
        for revenue in (None, '', 'abc', 0, -5, float('inf')):
            with self.assertRaises(ValueError):
                handle('peers', {**REQUEST, 'revenue': revenue})

    def test_pitch_drops_invented_themes_and_citations(self):
        peers = handle('peers', REQUEST)
        operations = next(item['id'] for item in peers['initiatives'] if item['company'] == 'Edge Ltd.')
        reply = {'priorities': [
            {'theme': 'Operations & manufacturing', 'benefit': 'It can help.', 'evidence_ids': [operations, 'R999']},
            {'theme': 'Invented theme', 'benefit': 'No'},
        ]}
        with patch.object(consultant, '_call_groq', return_value=reply):
            result = handle('pitch', REQUEST)
        self.assertEqual(
            [item['theme'] for item in result['priorities']],
            ['Operations & manufacturing', 'Clinical care & diagnostics'],
        )
        self.assertEqual(result['priorities'][0]['evidence_ids'], [operations])

    def test_missing_key_gives_a_safe_message(self):
        with self.assertRaisesRegex(consultant.ConsultantUnavailable, 'not configured'):
            handle('pitch', REQUEST, key=None)

    def test_answer_focuses_on_the_asked_initiative_and_keeps_steps(self):
        reply = {'summary': 'Yes, you can.', 'sections': [
            {'title': 'Route', 'steps': True, 'points': ['Find missing data fields.', 'You lag your peers.']},
        ]}
        with patch.object(consultant, '_call_groq', return_value=reply) as call:
            result = handle('ask', {
                **REQUEST, 'question': 'How do we do this?',
                'focus': {'company': 'Edge Ltd.', 'topic': 'Quality inspection in manufacturing'},
            })
        prompt = call.call_args.args[0]
        data = json.loads(prompt[prompt.index('\n') + 1:])
        self.assertEqual([item['company'] for item in data['records_in_question']], ['Edge Ltd.'])
        self.assertEqual(result['sections'][0]['points'], ['Find missing data fields.'])

    def test_invented_percentages_are_removed(self):
        self.assertEqual(
            consultant._advice_text('Track turnaround time (target 15-20% faster). Expect 30% savings.', 400),
            'Track turnaround time.',
        )
        self.assertEqual(consultant._advice_text('They report 12% gains.', 400, 'gains of 12%'), 'They report 12% gains.')

    def ask(self, route, answer, found):
        def groq(message, key, model, system=None):
            return route if system == consultant.ROUTER_PROMPT else answer

        with patch.object(consultant, '_call_groq', side_effect=groq):
            with patch.object(consultant, '_search_web', return_value=found) as search:
                result = consultant.handle(
                    'ask', {**REQUEST, 'question': 'What about robotic surgery?'},
                    load_rows=lambda source: ROWS, load_details=lambda source, keys: [],
                    load_chunk=lambda source, record: '', group_of=server.initiative_group,
                    key_of=server.company_key,
                    setting={'GROQ_API_KEY': 'g', 'TAVILY_API_KEY': 't'}.get,
                )
        return result, search

    def test_uncovered_question_searches_without_the_client_name_and_links_pages(self):
        found = [{'id': 'W1', 'type': 'Website', 'title': 'Robotics', 'url': 'https://example.org/a',
                  'site': 'example.org', 'content': 'Robotic surgery.'}]
        result, search = self.ask(
            {'search': True, 'query': 'client limited robotic surgery'},
            {'summary': 'Found on the web.', 'evidence_ids': ['W1', 'W9']}, found,
        )
        search.assert_called_once_with('robotic surgery', 't')
        self.assertEqual([item['url'] for item in result['web_sources']], ['https://example.org/a'])
        self.assertEqual(result['evidence_ids'], [])

    def test_covered_question_does_not_search(self):
        result, search = self.ask({'search': False}, {'summary': 'From the reports.'}, [])
        search.assert_not_called()
        self.assertEqual(result['web_sources'], [])

    def cost(self, chunk, found):
        with patch.object(consultant, '_call_groq') as groq:
            with patch.object(consultant, '_search_web', return_value=found):
                result = consultant.handle(
                    'ask', {**REQUEST, 'question': 'How much did they invest in quality inspection?'},
                    load_rows=lambda source: ROWS, load_details=lambda source, keys: [],
                    load_chunk=lambda source, record: '', group_of=server.initiative_group,
                    key_of=server.company_key, setting={'TAVILY_API_KEY': 't'}.get,
                    load_texts=lambda source, companies: {
                        ('Edge Ltd.', 'Quality inspection in manufacturing'): {'chunk': chunk, 'record': {}}
                    },
                )
        groq.assert_not_called()
        return result

    def test_investment_quotes_the_annual_report(self):
        result = self.cost('We invested ₹4 crore in AI inspection this year.', [])
        self.assertIn('We invested ₹4 crore in AI inspection this year.', result['sections'][0]['points'][1])

    def test_unstated_investment_is_not_guessed_from_unrelated_pages(self):
        found = [{'type': 'Website', 'title': 'Costs', 'url': 'https://example.org', 'site': 'example.org',
                  'content': 'Hospitals invest $150,000 in AI tools.'}]
        result = self.cost('AI is used for inspection.', found)
        text = ' '.join(result['sections'][0]['points'])
        self.assertIn('not mentioned by the company', text)
        self.assertNotIn('150,000', text)
        self.assertEqual(result['web_sources'], [])

    def test_initials_and_site_boilerplate_are_not_matches(self):
        self.assertEqual(consultant._brand('I O L Chemicals Ltd.'), 'iol')
        self.assertEqual(consultant._spend_sentence(
            'Fund invests $30M in Apex Hospitals. This title was summarized by AI from the post below.', 'apex'
        ), '')

    def test_other_money_near_an_ai_mention_is_not_ai_spend(self):
        for text in (
            'Max Plans Over ₹1,000 Crore Investment for New Pune Hospital AI Summary Max announced it.',
            'Max Investors Documents AI ₹ 501 -2.35% close price.',
        ):
            self.assertEqual(consultant._spend_sentence(text, 'max'), '', text)
        text = 'Max will invest ₹50 crore in AI diagnostics.'
        self.assertEqual(consultant._spend_sentence(text, 'max'), text)
        self.assertEqual(
            consultant._spend_sentence('Max set an AI budget of Rs. 12 crore.', 'max'),
            'Max set an AI budget of Rs 12 crore.',
        )


    def test_vendor_prices_are_not_shown(self):
        found = [{'type': 'Website', 'title': 'Pricing', 'url': 'https://vendor.in', 'site': 'vendor.in',
                  'content': 'AI inspection software costs ₹5-15 lakh to set up.'}]
        result = self.cost('AI is used for inspection.', found)
        self.assertIn('No info found on this.', result['summary'])
        self.assertNotIn('lakh', json.dumps(result, ensure_ascii=False))
        self.assertEqual(result['web_sources'], [])


class InitiativeGroupTests(unittest.TestCase):
    def test_words_shared_with_clinical_work_do_not_misfile_initiatives(self):
        expected = {
            'AI-enabled enzyme discovery and in-silico screening': 'Drug discovery & R&D',
            'AI-enabled recruitment and screening': 'Other AI initiatives',
            'Industrial automation using AI': 'Other AI initiatives',
            'AI-enabled stroke imaging': 'Clinical care & diagnostics',
            'AI Screening for Breast Cancer': 'Clinical care & diagnostics',
            'AI Training for Healthcare Professionals': 'AI capability & training',
        }
        for topic, group in expected.items():
            self.assertEqual(server.initiative_group(topic), group, topic)


if __name__ == '__main__':
    unittest.main()

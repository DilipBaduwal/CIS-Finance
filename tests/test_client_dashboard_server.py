from contextlib import nullcontext
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from time import time

from client_dashboard import server


class DatabaseUrlTests(unittest.TestCase):
    def test_environment_database_url_takes_precedence(self):
        with patch.dict(server.os.environ, {'DATABASE_URL': ' postgresql://env.example/db '}):
            self.assertEqual(server.db_url(), 'postgresql://env.example/db')

    def test_repository_env_file_remains_a_local_development_fallback(self):
        with TemporaryDirectory() as directory:
            repository = Path(directory)
            dashboard_root = repository / 'client_dashboard'
            dashboard_root.mkdir()
            (repository / '.env').write_text(
                'DATABASE_URL="postgresql://local.example/db"\n',
                encoding='utf-8',
            )
            with patch.object(server, 'ROOT', dashboard_root):
                with patch.dict(server.os.environ, {'DATABASE_URL': ''}):
                    self.assertEqual(server.db_url(), 'postgresql://local.example/db')


class DetailRowsCacheTests(unittest.TestCase):
    def setUp(self):
        self.original_cache = server._detail_rows_cache['jev']
        server._detail_rows_cache['jev'] = {}

    def tearDown(self):
        server._detail_rows_cache['jev'] = self.original_cache

    def test_retries_connection_failure_and_caches_company_rows(self):
        columns = (
            'company',
            'merged_topic',
            'merged_score',
            'status',
            'ai_explanation',
            'has_source_chunk',
        )
        values = (
            'Example Ltd.',
            'AI diagnostics',
            4,
            'pilot',
            'Example evidence',
            True,
        )

        connections = []
        for execute_side_effect in (
            server.psycopg.OperationalError('connection closed'),
            None,
        ):
            connection = MagicMock()
            connection.transaction.return_value = nullcontext()
            cursor = MagicMock()
            cursor.__enter__.return_value = cursor
            cursor.__exit__.return_value = False
            cursor.description = [SimpleNamespace(name=name) for name in columns]
            cursor.fetchall.return_value = [values]
            cursor.execute.side_effect = execute_side_effect
            connection.cursor.return_value = cursor
            connections.append(connection)

        with patch.object(server.psycopg, 'connect', side_effect=connections) as connect:
            rows = server._load_detail_rows(
                'jev',
                'company',
                'Example Ltd.',
                ['Example Ltd.'],
            )
            cached_rows = server._load_detail_rows(
                'jev',
                'company',
                'Example Ltd.',
                ['Example Ltd.'],
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['merged_topic'], 'AI diagnostics')
        self.assertEqual(cached_rows, rows)
        self.assertEqual(connect.call_count, 2)
        for connection in connections:
            connection.close.assert_called_once()


class PersistentResponseCacheTests(unittest.TestCase):
    def test_expired_local_response_is_served_and_refresh_is_scheduled(self):
        body = {'source': 'jev', 'rows': [{'company_name': 'Example Ltd.'}]}
        filters = {'source': 'jev'}
        key = server._response_cache_key('jev', filters, False, None, None)
        previous_entry = server._response_cache.get(key)
        server._response_cache[key] = {
            'saved_at': time() - server.CACHE_TTL_SECONDS - 1,
            'body': body,
        }
        thread = MagicMock()

        try:
            with patch.object(server, 'Thread', return_value=thread) as thread_factory:
                with patch.object(server, 'rows', side_effect=AssertionError('Should refresh asynchronously')):
                    cached_body, state, age = server._cached_api_data(
                        'jev', filters, False, None, None
                    )

            self.assertIs(cached_body, body)
            self.assertEqual(state, 'stale')
            self.assertGreaterEqual(age, server.CACHE_TTL_SECONDS)
            thread_factory.assert_called_once()
            thread.start.assert_called_once()
        finally:
            server._refreshing_response_keys.discard(key)
            if previous_entry is None:
                server._response_cache.pop(key, None)
            else:
                server._response_cache[key] = previous_entry


class InitiativeSummaryTests(unittest.TestCase):
    def setUp(self):
        self.original_cache = server._summary_cache.copy()
        server._summary_cache.clear()

    def tearDown(self):
        server._summary_cache.clear()
        server._summary_cache.update(self.original_cache)

    def test_initiative_scope_includes_each_source_description(self):
        source_rows = [
            {
                'company_name': 'Example Pharma Ltd.',
                'is_master_company': True,
                'industry_group': 'Pharmaceuticals',
                'merged_topic': 'AI drug discovery',
                'merged_score': 5,
                'status': 'implemented',
                'ai_explanation': 'Uses machine learning to identify candidate molecules.',
            },
            {
                'company_name': 'Sample Labs Ltd.',
                'is_master_company': True,
                'industry_group': 'Pharmaceuticals',
                'merged_topic': 'AI-assisted formulation research',
                'merged_score': 3,
                'status': 'pilot',
                'ai_explanation': 'Applies AI to improve formulation research workflows.',
            },
        ]
        scope = {'kind': 'initiative', 'value': 'Drug discovery & R&D'}

        with patch.object(server, 'rows', return_value=source_rows):
            context = server._summary_context('jev', {}, scope)

        self.assertEqual(context['company_count'], 2)
        self.assertEqual(context['initiative_count'], 2)
        self.assertEqual(context['implementation_stage_distribution'], [
            {'name': 'implemented', 'count': 1},
            {'name': 'pilot', 'count': 1},
        ])
        self.assertEqual(context['industry_distribution'], [{
            'industry': 'Pharmaceuticals',
            'company_count': 2,
        }])
        self.assertEqual(
            [company['initiatives'][0]['summary'] for company in context['companies']],
            [
                'Uses machine learning to identify candidate molecules.',
                'Applies AI to improve formulation research workflows.',
            ],
        )

    def test_initiative_prompt_contains_records_and_rejects_source_only_reply(self):
        context = {
            'source': 'JEV',
            'company_count': 1,
            'initiative_count': 1,
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'companies': [{
                'name': 'Example Pharma Ltd.',
                'initiatives': [{
                    'name': 'AI drug discovery',
                    'summary': 'Uses machine learning to identify candidate molecules.',
                }],
            }],
        }
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.read.return_value = json.dumps({
            'choices': [{'message': {'content': 'Executive Summary\n\nSource: JEV'}}]
        }).encode()
        settings = {'GROQ_API_KEY': 'test-key', 'GROQ_MODEL': 'test-model'}

        with patch.object(server, '_dashboard_setting', side_effect=settings.get):
            with patch.object(server.urllib.request, 'urlopen', return_value=response) as urlopen:
                with self.assertRaisesRegex(RuntimeError, 'incomplete summary'):
                    server._groq_summary(context)

        payload = json.loads(urlopen.call_args.args[0].data)
        prompt = payload['messages'][1]['content']
        self.assertIn('selected records', prompt)
        self.assertIn('Uses machine learning to identify candidate molecules.', prompt)
        self.assertIn('avoid numbers', prompt.lower())

    def test_initiative_summary_rejects_tabular_data_dump(self):
        context = {
            'source': 'JEV',
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'companies': [],
        }
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.read.return_value = json.dumps({
            'choices': [{
                'message': {
                    'content': 'Company\tInitiative\tScore\n' + ('Example Ltd.\tAI research\t5\n' * 8)
                }
            }]
        }).encode()
        settings = {'GROQ_API_KEY': 'test-key', 'GROQ_MODEL': 'test-model'}

        with patch.object(server, '_dashboard_setting', side_effect=settings.get):
            with patch.object(server.urllib.request, 'urlopen', return_value=response):
                with self.assertRaisesRegex(RuntimeError, 'report instead of a concise executive summary'):
                    server._groq_summary(context)

    def test_initiative_summary_accepts_numbered_section_headings(self):
        context = {
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'companies': [],
        }
        summary = (
            '1. Industry Patterns\nAI supports research and formulation workflows across the supplied records. '
            'Reported applications include discovery, synthesis planning, and quality monitoring. '
            'These examples describe varied points in the research process, rather than a single standard '
            'deployment pattern.\n\n'
            '2. Current Gaps\nThe records provide limited comparable detail about validation methods, '
            'performance measures, governance, and integration into existing scientific workflows. '
            'Recorded stage and score should not be treated as evidence of clinical or commercial results.\n\n'
            '3. Future Opportunities\nFurther work could document model evaluation, reproducibility, '
            'human review, data quality, and ongoing monitoring. These are possible areas for development, '
            'not claims about work already completed.'
        )
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.read.return_value = json.dumps({
            'choices': [{'message': {'content': summary}}]
        }).encode()
        settings = {'GROQ_API_KEY': 'test-key', 'GROQ_MODEL': 'test-model'}

        with patch.object(server, '_dashboard_setting', side_effect=settings.get):
            with patch.object(server.urllib.request, 'urlopen', return_value=response):
                self.assertEqual(server._groq_summary(context), summary)

    def test_provider_error_does_not_expose_secret_to_client(self):
        secret = 'test-groq-secret'
        upstream_error = server.urllib.error.HTTPError(
            'https://api.groq.com/openai/v1/chat/completions',
            401,
            'Unauthorized',
            {},
            BytesIO(json.dumps({'error': {'message': f'Invalid API key: {secret}'}}).encode()),
        )
        settings = {'GROQ_API_KEY': secret, 'GROQ_MODEL': 'test-model'}
        context = {
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'companies': [],
        }

        with patch.object(server, '_dashboard_setting', side_effect=settings.get):
            with patch.object(server.urllib.request, 'urlopen', side_effect=upstream_error):
                with self.assertRaises(RuntimeError) as raised:
                    server._groq_summary(context)

        public_error = server._summary_error_for_client(raised.exception)
        self.assertEqual(public_error, 'AI summary authorization failed. Contact the dashboard administrator.')
        self.assertNotIn(secret, public_error)
        self.assertNotIn('Invalid API key', public_error)

    def test_initiative_report_covers_every_record_and_paginates(self):
        initiatives = [
            {
                'name': f'Initiative {index}',
                'score': 5 if index <= 11 else 3,
                'implementation_stage': 'implemented' if index <= 11 else 'pilot' if index <= 14 else 'planned',
                'summary': (
                    f'Evidence summary for initiative {index} describes its recorded AI use case. '
                    'The source identifies the workflow, current use, and reported limitations. '
                ) * 4,
            }
            for index in range(1, 17)
        ]
        company_initiatives = {index: [] for index in range(1, 15)}
        for index, initiative in enumerate(initiatives, start=1):
            company_index = index if index <= 12 else 13 + (index - 13) // 2
            company_initiatives[company_index].append(initiative)
        industries = {
            **{index: 'Pharmaceuticals' for index in range(1, 11)},
            11: 'Hospital',
            12: 'Hospital',
            13: 'Biotechnology',
            14: 'Healthcare Service Provider',
        }
        context = {
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'company_count': 14,
            'initiative_count': 16,
            'scored_initiative_count': 16,
            'unscored_initiative_count': 0,
            'average_score': 4.31,
            'implementation_stage_distribution': [
                {'name': 'implemented', 'count': 11},
                {'name': 'pilot', 'count': 3},
                {'name': 'planned', 'count': 2},
            ],
            'industry_distribution': [
                {'industry': 'Pharmaceuticals', 'company_count': 10},
                {'industry': 'Hospital', 'company_count': 2},
                {'industry': 'Biotechnology', 'company_count': 1},
                {'industry': 'Healthcare Service Provider', 'company_count': 1},
            ],
            'companies': [
                {
                    'name': f'Company {index}',
                    'industry': industries[index],
                    'initiative_count': len(company_initiatives[index]),
                    'initiatives': company_initiatives[index],
                }
                for index in range(1, 15)
            ],
        }
        long_analysis = (
            'The records describe AI-supported drug design, formulation research, and workflow '
            'automation across a varied set of research settings. Current activity ranges from '
            'implemented models to pilots and stated plans. The evidence suggests practical '
            'opportunities to improve data quality, connect models to established scientific '
            'workflows, and assess reliability with domain experts. Future work could prioritize '
            'transparent validation, reproducibility, appropriate human review, and monitoring '
            'for model drift. Companies may also benefit from documenting where AI contributes '
            'to candidate selection, synthesis planning, formulation, or quality monitoring. '
            'These are prospective considerations rather than claims about current outcomes. '
        )
        narrative = '\n\n'.join(
            f'### {section}\n{long_analysis}'
            for section in ('Industry Patterns', 'Current Gaps', 'Future Opportunities')
        )
        compacted_analysis = server._compact_industry_analysis(narrative)
        self.assertEqual(compacted_analysis.count('...'), 3)
        report = server._initiative_summary(context, narrative)
        for index in range(1, 17):
            self.assertIn(f'Initiative {index}', report)
            self.assertIn(f'Evidence summary for initiative {index}', report)

        pdf = server._summary_pdf(
            report, 'jev', 14, 16, '10 Dec 2026 16:00 IST',
            'Drug discovery & R&D — Industry Analysis'
        )

        page_count = pdf.count(b'/Type /Page /Parent')
        self.assertGreaterEqual(page_count, 2)
        self.assertLessEqual(page_count, 3)
        self.assertIn(b'11 implemented, 3 pilot, 2 planned', pdf)
        self.assertIn(b'Initiative 16', pdf)
        self.assertIn(b'CATEGORY INDUSTRY ANALYSIS', pdf)

    def test_initiative_summary_title_names_the_selected_category(self):
        context = {
            'scope': {'kind': 'initiative', 'value': 'Drug discovery & R&D'},
            'company_count': 14,
            'initiative_count': 16,
            'scored_initiative_count': 16,
            'unscored_initiative_count': 0,
            'average_score': 4.31,
            'companies': [],
            'implementation_stage_distribution': [
                {'name': 'implemented', 'count': 11},
                {'name': 'pilot', 'count': 3},
                {'name': 'planned', 'count': 2},
            ],
            'industry_distribution': [],
        }
        summary = (
            '### Industry Patterns\nThe records describe research, formulation, and discovery workflows.\n\n'
            '### Current Gaps\nThe available descriptions provide limited comparable validation detail.\n\n'
            '### Future Opportunities\nFuture work could document model evaluation and human review.'
        )

        with patch.object(server, '_summary_context', return_value=context):
            with patch.object(server, '_groq_summary', return_value=summary):
                with patch.object(server, '_summary_pdf', return_value=b'%PDF'):
                    result = server.create_executive_summary(
                        'jev', {}, {'kind': 'initiative', 'value': 'Drug discovery & R&D'}
                    )

        self.assertEqual(result['title'], 'Drug discovery & R&D — Industry Analysis')
        self.assertEqual(result['initiative_count'], 16)


if __name__ == '__main__':
    unittest.main()


def test_chart_selection_is_accepted_and_applied_to_summaries():
    filters = server._summary_filters({'area': 'Drug discovery & R&D', 'stage': 'pilot|planned', 'score': '5'})
    assert filters == {'area': 'Drug discovery & R&D', 'stage': 'pilot|planned', 'score': '5'}
    row = {'merged_topic': 'AI drug discovery', 'status': 'Planned', 'merged_score': 5}
    area = server.initiative_group(row['merged_topic'])
    assert server._matches_cross_filters(row, {'area': area, 'stage': 'pilot|planned', 'score': '5'})
    assert not server._matches_cross_filters(row, {'area': area, 'stage': 'implemented'})
    assert not server._matches_cross_filters(row, {'area': 'Another area'})

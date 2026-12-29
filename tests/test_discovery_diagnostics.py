import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from app.discovery import DiscoveryCache, parse_discovery_output


class DiscoveryDiagnosticsTests(unittest.TestCase):
    def test_counts_survive_parse_and_cache_without_private_values(self):
        raw = dict(version=1, status='ok', libraries=['PrimarySync'], albums=[],
                   diagnostics={'private':dict(status='ok', returned=2, accepted=1, errors=1,
                                               url='secret-url'),
                                'shared':dict(status='denied', http_status=403, returned=True,
                                              message='secret-email')})
        found = parse_discovery_output(json.dumps(raw).encode())
        with sqlite3.connect(':memory:') as db:
            cache = DiscoveryCache(db)
            cache.set('local-id', **found)
            self.assertEqual(cache.get('local-id')['diagnostics'], {
                'private':dict(status='ok', returned=2, accepted=1, errors=1),
                'shared':dict(status='denied', http_status=403)})

    def test_engine_distinguishes_empty_error_and_owner_share(self):
        from pyicloud_ipd.services.photos import PhotosService

        service = object.__new__(PhotosService)
        service._service_root = 'https://example.invalid'
        service.session = Mock()
        service.zone_id = {'zoneName':'PrimarySync'}
        service.params = {}
        service.library_type = "private"
        service.ignore_indexing_state = False
        service._eager_indexing = False

        def zones(data, status=200):
            from requests import Response
            response = Response()
            response.status_code = status
            response._content = json.dumps(data).encode()
            service.session.post.return_value = response

        zones({'zones':[]})
        report = {}
        self.assertEqual(service._fetch_libraries('shared', report), {})
        self.assertEqual(report, dict(status='ok', http_status=200, returned=0,
                                     errors=0, deleted=0, accepted=0, available=0, shared=0))
        zones({'zones':[], 'error':'sensitive-debug-text'}, 403)
        report = {}
        self.assertEqual(service._fetch_libraries('shared', report), {})
        self.assertEqual(report, dict(status='denied', http_status=403))

        zones({'zones':[{'zoneID':{'zoneName':'PrimarySync'}},
                        {'zoneID':{'zoneName':'SharedSync-example'}},
                        {'serverErrorCode':'ZONE_NOT_FOUND'}]})
        report = {}
        with patch('pyicloud_ipd.services.photos.PhotoLibrary') as library:
            library.return_value.library_type = 'shared'
            found = service._fetch_libraries('private', report)
        self.assertIs(found['PrimarySync'], service)
        self.assertEqual(library.call_args.kwargs['library_type'], 'shared')
        self.assertEqual(report, dict(status='ok', http_status=200, returned=3,
                                     errors=1, deleted=0, accepted=2, available=2, shared=1))

        report = {}
        with patch('pyicloud_ipd.services.photos.PhotoLibrary', side_effect=ValueError('private detail')):
            self.assertEqual(service._fetch_libraries('private', report), {'PrimarySync':service})
        self.assertEqual(report, dict(status='catalog_error', http_status=200, returned=3,
                                     errors=1, deleted=0, accepted=2, available=1, shared=0))

    def test_check_authenticate_removes_response_hook(self):
        from icloudpd.photojetty_session import Check, Outcome, check_response

        for raises in (False, True):
            with self.subTest(raises=raises):
                checker = object.__new__(Check)
                checker.session_data = {'session_token': 'tok'}
                checker.session = Mock(hooks={'response': []})
                checker.params = {}
                if raises:
                    checker._validate_token = Mock(side_effect=Outcome('limited'))
                    with self.assertRaises(Outcome):
                        checker.authenticate()
                else:
                    checker._validate_token = Mock(return_value={
                        'dsInfo': {'dsid': '1'}, 'webservices': {'photos': {}},
                        'hsaChallengeRequired': False,
                    })
                    checker.authenticate()
                self.assertNotIn(check_response, checker.session.hooks['response'])

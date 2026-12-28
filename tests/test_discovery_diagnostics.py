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
        service.ignore_indexing_state = False
        service._eager_indexing = False

        def zones(data, status=200):
            service.session.post.return_value = Mock(status_code=status)
            service.session.post.return_value.json.return_value = data

        zones({'zones':[]})
        report = {}
        self.assertEqual(service._fetch_libraries('shared', report), {})
        self.assertEqual(report, dict(status='ok', http_status=200, returned=0,
                                     errors=0, deleted=0, accepted=0, shared=0))
        zones({'error':'sensitive-debug-text'}, 403)
        report = {}
        self.assertEqual(service._fetch_libraries('shared', report), {})
        self.assertEqual(report, dict(status='denied', http_status=403))

        zones({'zones':[{'zoneID':{'zoneName':'PrimarySync'}},
                        {'zoneID':{'zoneName':'SharedSync-example'}},
                        {'serverErrorCode':'ZONE_NOT_FOUND'}]})
        report = {}
        with patch('pyicloud_ipd.services.photos.PhotoLibrary') as library:
            found = service._fetch_libraries('private', report)
        self.assertIs(found['PrimarySync'], service)
        self.assertEqual(library.call_args.kwargs['library_type'], 'shared')
        self.assertEqual(report, dict(status='ok', http_status=200, returned=3,
                                     errors=1, deleted=0, accepted=2, shared=1))

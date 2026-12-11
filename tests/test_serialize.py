import json
import tempfile
import unittest
import warnings
from pathlib import Path
import random

import hypothesis_jsonschema
import pytest
from hypothesis import given, settings, HealthCheck
from jsonschema import ValidationError

import mmif as mmifpkg
from mmif.serialize import *
from mmif.serialize.model import *
from mmif.serialize.view import ContainsDict, ErrorDict, ViewMetadata
from mmif.vocabulary import AnnotationTypes, DocumentTypes, ThingType
from tests.mmif_examples import *

# Flags for skipping tests
DEBUG = False
SKIP_SCHEMA = True, "Not skipping TestSchema by default"
# skipping jsonschema testing until vocab-type level validation is fully implemented 
# (https://github.com/clamsproject/mmif-python/issues/309)
not_existing_attype = 'http://not.existing/type'
tester_appname = 'http://not.existing/app'


class TestPackageExports(unittest.TestCase):

    def test_literal_all_matches_submodules(self):
        import mmif.serialize as serialize
        expected = {name for module in (serialize.annotation, serialize.mmif,
                                        serialize.producer, serialize.view)
                    for name in module.__all__}
        self.assertEqual(set(serialize.__all__), expected)


class TestMmif(unittest.TestCase):

    def setUp(self) -> None:
        self.mmif_examples_json = {k: json.loads(v) for k, v in MMIF_EXAMPLES.items()}

    def test_init_from_bytes(self):
        mmif_from_str = Mmif(MMIF_EXAMPLES['everything'])
        mmif_from_bytes = Mmif(MMIF_EXAMPLES['everything'].encode('utf8'))
        self.assertEqual(mmif_from_str, mmif_from_bytes)

    def test_str_mmif_deserialize(self):
        for i, example in MMIF_EXAMPLES.items():
            if i.startswith('mmif_'):
                try:
                    mmif_obj = Mmif(example)
                except ValidationError:
                    self.fail(f"example {i}")
                self.assertEqual(mmif_obj.serialize(pretty=True), Mmif(mmif_obj.serialize()).serialize(pretty=True), f'Failed on {i}')

    def test_json_mmif_deserialize(self):
        for i, example in MMIF_EXAMPLES.items():
            example = json.loads(example)
            try:
                mmif_obj = Mmif(example)
            except ValidationError as ve:
                self.fail(ve.message)
            for document in mmif_obj.documents:
                self.assertIn('_type', document.__dict__)
            for view in mmif_obj.views:
                for annotation in view.annotations:
                    self.assertIn('_type', annotation.__dict__)
            self.assertTrue('id' in list(mmif_obj.views._items.values())[0].__dict__)
            self.assertEqual(mmif_obj.serialize(pretty=True), Mmif(json.loads(mmif_obj.serialize())).serialize(pretty=True), f'Failed on {i}')

    def test_str_vs_json_deserialize(self):
        for i, example in MMIF_EXAMPLES.items():
            if not i.startswith('mmif_'):
                continue
            str_mmif_obj = Mmif(example)
            json_mmif_obj = Mmif(json.loads(example))
            self.assertEqual(str_mmif_obj.serialize(pretty=True), json_mmif_obj.serialize(pretty=True), f'Failed on {i}')

    def test_old_short_ids_in_id_lists_are_prefixed(self):
        # 1.0.x files reference annotations by short ID, also in lists;
        # document IDs in those lists are left alone
        mmif_obj = Mmif(MMIF_EXAMPLES['mmif_old_shortid_idlists'])
        view = mmif_obj['v1']
        self.assertEqual(['v1:tp1', 'v1:tp2', 'v1:tp3'],
                         view['v1:tf1'].get_property('targets'))
        contain = view.metadata.contains[AnnotationTypes.TimeFrame]
        self.assertEqual(['v1:tp2'], contain['representatives'])
        self.assertEqual('m1', contain['document'])
        self.assertEqual(['v1:tp2'], view['v1:tf1'].get_property('representatives'))

    def test_bad_mmif_deserialize_no_metadata(self):
        self.mmif_examples_json['everything'].pop('metadata')
        json_str = json.dumps(self.mmif_examples_json['everything'])
        try:
            _ = Mmif(json_str)
            self.fail()
        except ValidationError:
            pass

    def test_bad_mmif_deserialize_no_documents(self):
        self.mmif_examples_json['everything'].pop('documents')
        json_str = json.dumps(self.mmif_examples_json['everything'])
        try:
            _ = Mmif(json_str)
            self.fail()
        except ValidationError:
            pass

    def test_bad_mmif_deserialize_no_views(self):
        self.mmif_examples_json['everything'].pop('views')
        json_str = json.dumps(self.mmif_examples_json['everything'])
        try:
            _ = Mmif(json_str)
            self.fail()
        except ValidationError:
            pass

    def test_sanitized_serialize(self):
        mmif: Mmif = Mmif(self.mmif_examples_json['everything'])
        mmif.views.empty()
        v = mmif.new_view()
        v.metadata.app = tester_appname
        v.new_contain(AnnotationTypes.TimeFrame)
        self.assertEqual(0, len(Mmif(mmif.serialize(sanitize=True))[v.id].metadata.contains))
        v.new_annotation(AnnotationTypes.Annotation, fps='30', document='m1')
        # sanitizing applies to the output, the unused entry stays in the object
        self.assertEqual(2, len(Mmif(mmif.serialize())[v.id].metadata.contains))
        self.assertEqual(1, len(Mmif(mmif.serialize(sanitize=True))[v.id].metadata.contains))
        self.assertEqual(2, len(v.metadata.contains))

    def _mmif_with_serialization_work(self):
        """
        A MMIF for which `serialize()` has work to do: pending document
        properties, shared values to factor out, and an unused `contains`.
        """
        mmif_obj = self._mmif_with_two_documents()
        view = mmif_obj.new_view()
        view.metadata.app = tester_appname
        view.new_contain(AnnotationTypes.Region)
        for start in (0, 5):
            view.new_annotation(AnnotationTypes.TimeFrame, start=start,
                                end=start + 1, label='bars')
        mmif_obj['m1'].add_property('author', 'me')
        mmif_obj['doc2'].add_property('author', 'me')
        return mmif_obj, view

    def test_serialize_keeps_object_unchanged(self):
        mmif_obj, view = self._mmif_with_serialization_work()
        contains_before = [str(k) for k in view.metadata.contains.keys()]
        for sanitize in (False, True):
            mmif_obj.serialize(sanitize=sanitize)
            self.assertEqual(2, len(view.annotations))
            self.assertEqual(contains_before,
                             [str(k) for k in view.metadata.contains.keys()])
            for ann in view.annotations:
                self.assertEqual('bars', ann.properties['label'])
            self.assertEqual('me', mmif_obj['m1']._props_pending['author'])

    def test_serialize_is_repeatable(self):
        mmif_obj, _ = self._mmif_with_serialization_work()
        first = mmif_obj.serialize()
        str(mmif_obj)
        self.assertTrue(mmif_obj == mmif_obj)
        self.assertEqual(first, mmif_obj.serialize())

    def test_sanitize_writes_same_records(self):
        mmif_obj, view = self._mmif_with_serialization_work()
        plain = json.loads(mmif_obj.serialize())
        sanitized = json.loads(mmif_obj.serialize(sanitize=True))
        self.assertEqual(plain['views'][-1]['annotations'],
                         sanitized['views'][-1]['annotations'])
        self.assertIn(str(AnnotationTypes.Region), plain['views'][-1]['metadata']['contains'])
        self.assertNotIn(str(AnnotationTypes.Region), sanitized['views'][-1]['metadata']['contains'])

    def test_sanitize_drops_empty_contains_of_noncontentful_views(self):
        mmif_obj, states = self._mmif_with_view_states()
        states['warnings'].new_contain(AnnotationTypes.TimeFrame)
        states['error'].new_contain(AnnotationTypes.TimeFrame)
        views_out = {v['id']: v for v in
                     json.loads(mmif_obj.serialize(sanitize=True))['views']}
        for state in ('warnings', 'error'):
            self.assertNotIn('contains', views_out[states[state].id]['metadata'])
        self.assertEqual({}, views_out[states['empty'].id]['metadata']['contains'])

    def test_serialize_without_context_writes_records(self):
        # `m1` is used by earlier views of the example, so its record goes
        # to one of those; `doc2` is new, so its record goes to the last view
        mmif_obj, view = self._mmif_with_serialization_work()
        out = json.loads(mmif_obj.serialize(include_context=False))
        for view_out in out['views']:
            self.assertNotIn('timestamp', view_out['metadata'])
        records = [a for view_out in out['views']
                   for a in view_out['annotations']
                   if a['@type'] == str(AnnotationTypes.Annotation)
                   and a['properties'].get('author') == 'me']
        self.assertEqual(['m1', 'doc2'],
                         [a['properties']['document'] for a in records])

    def test_annotation_after_serialize_inherits_no_defaults(self):
        mmif_obj, view = self._mmif_with_serialization_work()
        self.assertIn('"label": "bars"', json.dumps(
            json.loads(mmif_obj.serialize())['views'][-1]['metadata']['contains']))
        added = view.new_annotation(AnnotationTypes.TimeFrame, start=10, end=11)
        self.assertNotIn('label', added)

    def test_capital_annotation_ids_skip_existing_ids(self):
        mmif_obj, view = self._mmif_with_serialization_work()
        view.new_annotation(AnnotationTypes.Annotation, aid='an_7',
                            document='m1', publisher='they')
        out = json.loads(mmif_obj.serialize())
        ids = [a['properties']['id'] for a in out['views'][-1]['annotations']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn(f'{view.id}:an_8', ids)
        # the counter is untouched, so a later live addition takes a low
        # number, and the next output still has unique ids
        view.new_annotation(AnnotationTypes.Annotation,
                            document='doc2', publisher='they')
        out = json.loads(mmif_obj.serialize())
        ids = [a['properties']['id'] for a in out['views'][-1]['annotations']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_new_view(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        old_view_count = len(mmif_obj.views)
        mmif_obj.new_view()  # just raise exception if this fails
        self.assertEqual(old_view_count+1, len(mmif_obj.views))

    def test_document_text(self):
        text = "Karen flew to New York."
        en = 'en'
        document = Document()
        document.id = 'm998'
        document.at_type = DocumentTypes.TextDocument
        document.properties.text_value = text
        self.assertEqual(document.properties.text_value, text)
        document.text_value = text
        self.assertEqual(document.text_value, text)
        document.properties.text_language = en
        serialized = document.serialize()
        plain_json = json.loads(serialized)
        deserialized = Document(serialized)
        self.assertEqual(deserialized.text_value, text)
        self.assertEqual(deserialized.text_language, en)
        self.assertEqual(deserialized.properties.text_value, text)
        self.assertEqual(deserialized.properties.text_language, en)
        self.assertEqual({'@value', '@language'}, plain_json['properties']['text'].keys())

    def test_document_empty_text(self):
        document = Document()
        document.id = 'm997'
        document.at_type = f"{ATTYPE_PREFIX}/TextDocument/{DocumentTypes._typevers['TextDocument']}"
        serialized = document.serialize()
        deserialized = Document(serialized)
        self.assertEqual(deserialized.properties.text_value, '')
        self.assertEqual(deserialized.properties.text_language, '')

    def test_document(self):
        document = Document(FRACTIONAL_EXAMPLES['doc_only'])
        serialized = document.serialize()
        plain_json = json.loads(serialized)
        self.assertEqual({'@type', 'properties'}, plain_json.keys())
        self.assertEqual({'id', 'location', 'mime'}, plain_json['properties'].keys())

    def test_add_documents(self):
        document_json = json.loads(FRACTIONAL_EXAMPLES['doc_only'])
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        old_documents_count = len(mmif_obj.documents)
        mmif_obj.add_document(Document(document_json))  
        self.assertEqual(old_documents_count+1, len(mmif_obj.documents))
        view_obj = mmif_obj.get_view_by_id('v1')
        doc_obj = Document(document_json)
        view_obj.add_document(doc_obj)
        self.assertEqual(doc_obj.parent, view_obj.id)
        
    def test_get_documents_by_view_id(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.assertEqual(len(mmif_obj.get_documents_in_view('v6')), 25)
        self.assertEqual(mmif_obj.get_documents_in_view('v6')[0],
                         mmif_obj['v6:td1'])
        self.assertEqual(len(mmif_obj.get_documents_in_view('v1')), 0)
        self.assertEqual(len(mmif_obj.get_documents_in_view('xxx')), 0)
        new_document = Document(FRACTIONAL_EXAMPLES['doc_only'])
        mmif_obj.add_document(new_document)
        self.assertEqual(len(mmif_obj.get_documents_in_view('v4')), 1)

    def test_get_document_by_metadata(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        mmif_obj.add_document(Document(FRACTIONAL_EXAMPLES['doc_only']))
        self.assertEqual(len(mmif_obj.get_documents_by_property("mime", "video/mpeg")), 1)
        self.assertEqual(len(mmif_obj.get_documents_by_property("mime", "text/plain")), 2)  # one from the original 'v4', one from the newly added here

    def test_get_documents_by_app(self):
        tesseract_appid = 'http://mmif.clams.ai/apps/tesseract/0.2.1'
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.assertEqual(len(mmif_obj.get_documents_by_app(tesseract_appid)), 25)
        self.assertEqual(len(mmif_obj.get_documents_by_app('xxx')), 0)
        new_document = Document({'@type': f"{ATTYPE_PREFIX}/TextDocument/{DocumentTypes._typevers['TextDocument']}",
                                 'properties': {'id': 'td999', 'text': {"@value": "HI"}}})
        mmif_obj['v6'].add_document(new_document)
        self.assertEqual(len(mmif_obj.get_documents_by_app(tesseract_appid)), 26)
        new_view = mmif_obj.new_view()
        new_view.metadata.app = tesseract_appid
        new_view.new_contain(DocumentTypes.TextDocument)
        new_view.add_document(new_document)
        self.assertEqual(len(mmif_obj.get_documents_by_app(tesseract_appid)), 27)

    def test_get_documents_by_type(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        # probably the worst way of testing...
        self.assertEqual(len(mmif_obj.get_documents_by_type(DocumentTypes.VideoDocument)), 1)
        self.assertEqual(len(mmif_obj.get_documents_by_type(DocumentTypes.TextDocument)), 26)

    def test_document_location_helpers(self):
        new_doc = Document()
        new_doc.id = "d1"
        file_path = "/var/archive/video-003.mp4"
        new_doc.properties.location = file_path
        self.assertEqual(new_doc.properties.location_scheme(), 'file')
        self.assertEqual(new_doc.properties.location_path_literal(), file_path)
        self.assertEqual(new_doc.properties.location_path_resolved(), file_path)
        # synonymous delegate method
        self.assertEqual(new_doc.location_path(), file_path)
        new_doc.location = "/var/archive/video-003.mp4"
        self.assertEqual(new_doc.location_scheme(), 'file')
        self.assertEqual(new_doc.location_path(), file_path)
        new_doc.location = f"ftp://localhost{file_path}"
        self.assertEqual(new_doc.location_scheme(), 'ftp')
        with self.assertRaises(ValueError):
            # because we don't have a handler for `ftp` scheme
            new_doc.location_path()
        self.assertEqual(new_doc.location_address(), f'localhost{file_path}')
        # round_trip = Document(new_doc.serialize())
        self.assertEqual(Document(new_doc.serialize()).serialize(), new_doc.serialize())
    
    def test_document_location_path_is_decoded(self):
        new_doc = Document()
        new_doc.id = "d1"
        # a `location` value is a URI, so its path part is percent-encoded
        locations = {
            'file:///a/The%20Justice/c.mp4': '/a/The Justice/c.mp4',
            'file:///a/b%231%3Fx.mp4': '/a/b#1?x.mp4',
            'file:///a/b%2520c.mp4': '/a/b%20c.mp4',
            'file:///a/%ED%95%9C%EA%B8%80.mp4': '/a/한글.mp4',
            'file:///a/b+c.mp4': '/a/b+c.mp4',
            'file:///a/plain.mp4': '/a/plain.mp4',
        }
        for location, file_path in locations.items():
            with self.subTest(location=location):
                new_doc.location = location
                # the stored value is not changed
                self.assertEqual(new_doc.location, location)
                props = new_doc.properties
                self.assertEqual(props.location_path_resolved(), file_path)
                self.assertEqual(props.location_path_literal(), file_path)
                self.assertEqual(new_doc.location_path(), file_path)
        # the literal path is decoded for any scheme
        new_doc.location = 'ftp://localhost/a/The%20Justice/c.mp4'
        self.assertEqual(new_doc.properties.location_path_literal(),
                         '/a/The Justice/c.mp4')

    def test_document_location_is_stored_as_valid_uri(self):
        new_doc = Document()
        new_doc.id = "d1"
        locations = {
            'file:///a/The Justice/c.mp4': 'file:///a/The%20Justice/c.mp4',
            'file:///a/한글.mp4': 'file:///a/%ED%95%9C%EA%B8%80.mp4',
            'https://example.com/a b.mp4?x=1#t=3':
                'https://example.com/a%20b.mp4?x=1#t=3',
            'baapb://cpb-aacip-123-4567890.video':
                'baapb://cpb-aacip-123-4567890.video',
        }
        for given, stored in locations.items():
            with self.subTest(location=given):
                new_doc.location = given
                self.assertEqual(new_doc.location, stored)
                # a valid URI is stored as it is
                new_doc.location = stored
                self.assertEqual(new_doc.location, stored)
        new_doc.location = 'file:///a/The Justice/c.mp4'
        self.assertEqual(new_doc.location_path(), '/a/The Justice/c.mp4')
        loaded = Document(new_doc.serialize())
        self.assertEqual(loaded.location, 'file:///a/The%20Justice/c.mp4')

    def test_document_location_path_round_trip(self):
        file_paths = ['/a/The Justice/c.mp4', '/a/b#1?x.mp4',
                      '/a/b%20c.mp4', '/a/한글.mp4']
        for file_path in file_paths:
            with self.subTest(file_path=file_path):
                new_doc = Document()
                new_doc.id = "d1"
                # a plain path is encoded into a `file` URI by the setter
                new_doc.location = file_path
                self.assertEqual(new_doc.location,
                                 Path(file_path).as_uri())
                self.assertEqual(new_doc.location_path(), file_path)
                # and survives serialization
                loaded = Document(new_doc.serialize())
                self.assertEqual(loaded.location, new_doc.location)
                self.assertEqual(loaded.location_path(), file_path)

    def test_document_location_helpers_http(self):
        new_doc = Document()
        new_doc.id = "d1"
        new_doc.location = f"https://example.com/"
        self.assertEqual(new_doc.location_scheme(), 'https')
        try:
            path = new_doc.location_path()
            self.assertTrue(Path(path).exists())
            f = open(path)
            content = f.read()
            self.assertTrue(isinstance(content, str))
            f.close()
        except ValueError:
            pytest.fail("failed to get path from https location")
        # round_trip = Document(new_doc.serialize())
        self.assertEqual(Document(new_doc.serialize()).serialize(), new_doc.serialize())

    def test_document_location_http_caching(self):
        import mmif_docloc_http
        mmif_docloc_http._cache.clear()
        test_url = "https://example.com/"
        self.assertNotIn(test_url, mmif_docloc_http._cache)
        new_doc = Document()
        new_doc.id = "d1"
        new_doc.location = test_url
        new_doc.location_path()
        self.assertIn(test_url, mmif_docloc_http._cache)
        # second call should use cache (same path returned)
        cached_path = mmif_docloc_http._cache[test_url]
        second_path = new_doc.location_path()
        self.assertEqual(cached_path, second_path)

    def test_get_documents_locations(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.assertEqual(1, len(mmif_obj.get_documents_locations(DocumentTypes.VideoDocument)))
        self.assertEqual(mmif_obj.get_document_location(DocumentTypes.VideoDocument), 
                         "file:///var/archive/video-002.mp4")
        self.assertEqual(mmif_obj.get_document_location(DocumentTypes.VideoDocument, path_only=True), 
                         "/var/archive/video-002.mp4")
        # TODO (angus-lherrou @ 9-23-2020): no text documents in documents list of raw.json,
        #  un-comment and fix if we add view searching to these methods
        # text document is there but no location is specified
        # self.assertEqual(0, len(mmif_obj.get_documents_locations(f'http://mmif.clams.ai/{__specver__}/vocabulary/TextDocument')))
        # self.assertEqual(mmif_obj.get_document_location(f'http://mmif.clams.ai/{__specver__}/vocabulary/TextDocument'), None)
        # audio document is not there
        self.assertEqual(0, len(mmif_obj.get_documents_locations(DocumentTypes.AudioDocument)))

    def test_get_view_by_id(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        try:
            _ = mmif_obj.get_view_by_id('v1')
        except KeyError:
            self.fail("didn't get v1")

        try:
            _ = mmif_obj.get_view_by_id('v555')
            self.fail("didn't raise exception on getting v55")
        except KeyError:
            pass

    def test_get_all_views_contain(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        views = mmif_obj.get_all_views_contain(AnnotationTypes.TimeFrame)
        self.assertEqual(4, len(views))
        # there is not such thing as `v0` of this type
        # but when you query views with a string (not by the AnnotationType object)
        # it should not perfomr "fuzzy" match and instead should do full string to string match
        views = mmif_obj.get_all_views_contain('http://mmif.clams.ai/vocabulary/TimeFrame/v0')
        self.assertEqual(0, len(views))
        views = mmif_obj.get_views_contain(DocumentTypes.TextDocument)
        self.assertEqual(2, len(views))
        views = mmif_obj.get_all_views_contain('http://vocab.lappsgrid.org/SemanticTag')
        self.assertEqual(1, len(views))
        views = mmif_obj.get_views_contain(
            AnnotationTypes.TimeFrame,
            DocumentTypes.TextDocument,
            AnnotationTypes.Alignment,
        )
        self.assertEqual(1, len(views))
        views = mmif_obj.get_all_views_contain(not_existing_attype)
        self.assertEqual(0, len(views))

    def test_get_view_contains(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        view = mmif_obj.get_view_contains('http://vocab.lappsgrid.org/SemanticTag')
        self.assertIsNotNone(view)
        self.assertEqual('v8', view.id)
        view = mmif_obj.get_view_contains([
            AnnotationTypes.TimeFrame,
            DocumentTypes.TextDocument,
            AnnotationTypes.Alignment,
        ])
        self.assertIsNotNone(view)
        self.assertEqual('v4', view.id)
        view = mmif_obj.get_view_contains(not_existing_attype)
        self.assertIsNone(view)

    def _mmif_with_view_states(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        states = {}
        for state in ('contentful', 'empty', 'warnings', 'error'):
            view = mmif_obj.new_view()
            view.metadata.app = tester_appname
            states[state] = view
        states['contentful'].new_annotation(AnnotationTypes.TimeFrame)
        states['warnings'].metadata.warnings = ['some warning']
        states['error'].set_error('some error', 'some trace')
        return mmif_obj, states

    def test_view_has_content(self):
        _, states = self._mmif_with_view_states()
        self.assertEqual(
            {state: view.has_content() for state, view in states.items()},
            {'contentful': True, 'empty': False, 'warnings': False, 'error': False})

    def test_get_last_contentful_view(self):
        mmif_obj, states = self._mmif_with_view_states()
        # empty, warnings, and error views appended later are all skipped
        self.assertEqual(states['contentful'].id,
                         mmif_obj.views.get_last_contentful_view().id)

    def test_get_last_contentful_view_is_none_without_content(self):
        mmif_obj, states = self._mmif_with_view_states()
        mmif_obj.views.empty()
        for state in ('empty', 'warnings', 'error'):
            mmif_obj.add_view(states[state])
        self.assertIsNone(mmif_obj.views.get_last_contentful_view())

    def test_capital_annotation_for_unknown_document_is_skipped(self):
        # a record pointing at a missing document, or at a view, is
        # reported and skipped on load
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        view = mmif_obj.new_view()
        view.metadata.app = tester_appname
        view.new_annotation(AnnotationTypes.Annotation, fps=30, document='nope')
        view.new_annotation(AnnotationTypes.Annotation, fps=30, document=view.id)
        with self.assertWarns(RuntimeWarning):
            reloaded = Mmif(mmif_obj.serialize())
        self.assertNotIn('fps', reloaded['m1'])

    def test_capital_annotations_go_to_empty_last_view(self):
        # an app that only adds document properties leaves an empty view,
        # which must still receive the generated Annotation
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        doc_props_view = mmif_obj.new_view()
        doc_props_view.metadata.app = tester_appname
        mmif_obj.documents[0].add_property('author', 'me')
        roundtrip = Mmif(mmif_obj.serialize())
        anns = list(roundtrip[doc_props_view.id].get_annotations(
            AnnotationTypes.Annotation, author='me'))
        self.assertEqual(1, len(anns))

    def _mmif_with_two_documents(self) -> Mmif:
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        doc2 = Document()
        doc2.at_type = DocumentTypes.TextDocument
        doc2.id = 'doc2'
        doc2.location = 'aScheme:///data/doc2.txt'
        mmif_obj.add_document(doc2)
        return mmif_obj

    def test_capital_annotations_repeated_generation(self):
        # pending props stay after conversion, so converting again must not
        # write them twice, also when a view holds several documents' props
        mmif_obj = self._mmif_with_two_documents()
        view = mmif_obj.new_view()
        view.metadata.app = tester_appname
        mmif_obj['m1'].add_property('author', 'me')
        mmif_obj['doc2'].add_property('author', 'you')
        mmif_obj.generate_capital_annotations()
        roundtrip = Mmif(mmif_obj.serialize())
        anns = list(roundtrip[view.id].get_annotations(AnnotationTypes.Annotation))
        self.assertEqual(2, len(anns))

    def test_capital_annotations_skip_value_in_multi_document_view(self):
        # a value already recorded for a document is skipped, even when the
        # earlier view also holds Annotations for other documents
        mmif_obj = self._mmif_with_two_documents()
        earlier = mmif_obj.new_view()
        earlier.metadata.app = tester_appname
        earlier.new_annotation(AnnotationTypes.Annotation, document='m1', author='me')
        earlier.new_annotation(AnnotationTypes.Annotation, document='doc2', author='you')
        mmif_obj = Mmif(mmif_obj.serialize())
        current = mmif_obj.new_view()
        current.metadata.app = tester_appname
        mmif_obj['m1'].add_property('author', 'me')
        roundtrip = Mmif(mmif_obj.serialize())
        anns = list(roundtrip[current.id].get_annotations(AnnotationTypes.Annotation))
        self.assertEqual(0, len(anns))

    def test_capital_annotations_shared_value(self):
        # a value shared by two documents is factored out into the view's
        # `contains` on serialization; it must be neither written twice
        # (`sanitize=True` converts pending props a second time) nor lost
        # on reload
        mmif_obj = self._mmif_with_two_documents()
        view = mmif_obj.new_view()
        view.metadata.app = tester_appname
        mmif_obj['m1'].add_property('fps', 29.97)
        mmif_obj['doc2'].add_property('fps', 29.97)
        roundtrip = Mmif(mmif_obj.serialize(sanitize=True))
        anns = list(roundtrip[view.id].get_annotations(AnnotationTypes.Annotation))
        self.assertEqual(2, len(anns))
        contain = roundtrip[view.id].metadata.contains.get(AnnotationTypes.Annotation)
        self.assertEqual(29.97, contain.get('fps'))
        for doc_id in ('m1', 'doc2'):
            self.assertEqual(29.97, roundtrip[doc_id].get_property('fps'))
        # a later app recording the same value again writes nothing
        later = roundtrip.new_view()
        later.metadata.app = tester_appname
        roundtrip['m1'].add_property('fps', 29.97)
        again = Mmif(roundtrip.serialize(sanitize=True))
        self.assertEqual(
            0, len(list(again[later.id].get_annotations(AnnotationTypes.Annotation))))

    def _mmif_with_app_views(self) -> Mmif:
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        for app, tags in (
                ('http://apps.clams.ai/swt-detection/v8.6', ['TemporalSegmentation']),
                ('http://apps.clams.ai/swt-detection/v8.7', ['TemporalSegmentation', 'SceneRecognition']),
                ('https://example.com/apps/foo/v1', []),
                ('http://apps.clams.ai/swt-detection/v8.6', ['TemporalSegmentation']),
        ):
            view = mmif_obj.new_view()
            view.metadata.app = app
            view.metadata.appTags = tags
        return mmif_obj

    def test_view_metadata_apptags(self):
        mmif_obj = self._mmif_with_app_views()
        reloaded = Mmif(mmif_obj.serialize())
        tagged, untagged = reloaded.views[-3], reloaded.views[-2]
        self.assertEqual(tagged.metadata.appTags,
                         ['TemporalSegmentation', 'SceneRecognition'])
        self.assertEqual(untagged.metadata.appTags, [])
        # an empty list is not serialized
        raw = json.loads(reloaded.serialize())
        self.assertNotIn('appTags', raw['views'][-2]['metadata'])

    def test_get_all_views_by_app(self):
        mmif_obj = self._mmif_with_app_views()
        new_ids = [v.id for v in mmif_obj.views][-4:]
        v86_a, v87, foo, v86_b = new_ids
        by_full = mmif_obj.get_all_views_by_app('http://apps.clams.ai/swt-detection/v8.6')
        self.assertEqual([v86_a, v86_b], [v.id for v in by_full])
        # first-party shorthand expands to the same URI
        by_short = mmif_obj.get_views_by_app('swt-detection/v8.6')
        self.assertEqual([v86_a, v86_b], [v.id for v in by_short])
        # several IDs are OR-ed, e.g. for a version range
        by_range = mmif_obj.get_views_by_app('swt-detection/v8.6', 'swt-detection/v8.7')
        self.assertEqual([v86_a, v87, v86_b], [v.id for v in by_range])
        # no wildcard or prefix matching
        self.assertEqual([], mmif_obj.get_views_by_app('swt-detection'))
        # third-party apps need the full URI
        self.assertEqual([], mmif_obj.get_views_by_app('foo/v1'))
        by_third = mmif_obj.get_views_by_app('https://example.com/apps/foo/v1')
        self.assertEqual([foo], [v.id for v in by_third])

    def test_get_view_by_app(self):
        mmif_obj = self._mmif_with_app_views()
        last_id = [v.id for v in mmif_obj.views][-1]
        self.assertEqual(last_id, mmif_obj.get_view_by_app('swt-detection/v8.6').id)
        self.assertIsNone(mmif_obj.get_view_by_app('not-existing-app/v1'))

    def test_get_all_views_by_apptag(self):
        mmif_obj = self._mmif_with_app_views()
        v86_a, v87, foo, v86_b = [v.id for v in mmif_obj.views][-4:]
        by_tag = mmif_obj.get_all_views_by_apptag('TemporalSegmentation')
        self.assertEqual([v86_a, v87, v86_b], [v.id for v in by_tag])
        # several tags are OR-ed
        by_tags = mmif_obj.get_views_by_apptag('SceneRecognition', 'NotATag')
        self.assertEqual([v87], [v.id for v in by_tags])
        self.assertEqual([], mmif_obj.get_views_by_apptag('NotATag'))

    def test_get_view_by_apptag(self):
        mmif_obj = self._mmif_with_app_views()
        last_id = [v.id for v in mmif_obj.views][-1]
        self.assertEqual(last_id, mmif_obj.get_view_by_apptag('TemporalSegmentation').id)
        self.assertIsNone(mmif_obj.get_view_by_apptag('NotATag'))

    def test_get_views_for_document(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        
        # top-level document
        self.assertEqual(5, len(mmif_obj.get_views_for_document('m1')))
        # generated document
        self.assertEqual(2, len(mmif_obj.get_views_for_document('v4:td1')))
        # non-existing document
        self.assertEqual(0, len(mmif_obj.get_views_for_document('m321321')))

    def test_get_alignments(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        views_and_alignments = mmif_obj.get_alignments(DocumentTypes.TextDocument, AnnotationTypes.TimeFrame)
        self.assertEqual(1, len(views_and_alignments))
        self.assertTrue('v4' in views_and_alignments)
        self.assertEqual(1, len(views_and_alignments['v4']))
        views_and_alignments = mmif_obj.get_alignments("http://vocab.lappsgrid.org/Token", AnnotationTypes.TimeFrame)
        self.assertEqual(1, len(views_and_alignments))
        self.assertTrue('v4' in views_and_alignments)
        self.assertEqual(28, len(views_and_alignments['v4']))
        views_and_alignments = mmif_obj.get_alignments(DocumentTypes.TextDocument, AnnotationTypes.BoundingBox)
        self.assertEqual(1, len(views_and_alignments))
        self.assertTrue('v6' in views_and_alignments)
    
    def test_cache_alignment(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        views_and_alignments = mmif_obj.get_alignments(DocumentTypes.TextDocument, AnnotationTypes.TimeFrame)
        for vid, alignments in views_and_alignments.items():
            v = mmif_obj[vid]
            for alignment in alignments:
                s = mmif_obj[alignment.get('source')]
                t = mmif_obj[alignment.get('target')]
                self.assertTrue(s.aligned_to_by(alignment).id.endswith(t.id))
                self.assertTrue(t.aligned_to_by(alignment).id.endswith(s.id))
            with self.assertWarns(RuntimeWarning):
                # this should not raise a warning, because we are using the cache
                v.new_annotation(AnnotationTypes.Alignment, source=alignment.get('source'), target='non-existing-target-id')

    def test_new_view_id(self):
        p = Mmif.view_prefix
        mmif_obj = Mmif(validate=False)
        a_view = mmif_obj.new_view()
        self.assertEqual(a_view.id, f'{p}0')
        b_view = View()
        b_view.id = f'{p}2'
        mmif_obj.add_view(b_view)
        self.assertEqual({f'{p}0', f'{p}2'}, set(mmif_obj.views._items.keys()))
        c_view = mmif_obj.new_view()
        self.assertEqual(c_view.id, f'{p}3')
        d_view = View()
        d_view.id = 'v4'
        mmif_obj.add_view(d_view)
        e_view = mmif_obj.new_view()
        self.assertEqual(e_view.id, f'{p}4')
        self.assertEqual(len(mmif_obj.views), 5)

    def test_get_annotations_of_labels(self):
        mmif_obj = Mmif(validate=False)
        v1 = mmif_obj.new_view()
        v1.new_contain(AnnotationTypes.TimeFrame, timeUnit='milliseconds')
        shot = v1.new_annotation(AnnotationTypes.TimeFrame, aid='tf_1',
                                 label='shot', start=0, end=10)
        speech = v1.new_annotation(AnnotationTypes.TimeFrame, aid='tf_2',
                                   label='speech', start=10, end=20)
        unlabeled = v1.new_annotation(AnnotationTypes.TimeFrame, aid='tf_3',
                                      start=20, end=30)
        v2 = mmif_obj.new_view()
        v2.new_contain(AnnotationTypes.TimeFrame, timeUnit='milliseconds')
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            legacy = v2.new_annotation(AnnotationTypes.TimeFrame, aid='tf_1',
                                       frameType='shot', start=30, end=40)
        v3 = mmif_obj.new_view()
        v3.new_contain(AnnotationTypes.BoundingBox)
        box = v3.new_annotation(AnnotationTypes.BoundingBox, aid='bb_1',
                                label='shot')

        def ids(*args, **kwargs):
            return [a.id for a in
                    mmif_obj.get_annotations_of_labels(*args, **kwargs)]

        tf = AnnotationTypes.TimeFrame
        # no filter: every TimeFrame across views, unlabeled included,
        # in view order; other types never leak in
        self.assertEqual(
            [shot.id, speech.id, unlabeled.id, legacy.id], ids(tf))
        # allow list drops unlabeled annotations and reads `frameType`
        self.assertEqual([shot.id, legacy.id], ids(tf, ['shot']))
        # ignore list keeps unlabeled annotations
        self.assertEqual([speech.id, unlabeled.id],
                         ids(tf, exclude_labels=['shot']))
        # ignore list is applied after the allow list
        self.assertEqual([], ids(tf, ['shot'], ['shot']))
        # label filtering works for any annotation type
        self.assertEqual([box.id],
                         ids(AnnotationTypes.BoundingBox, ['shot']))
        # any iterable works, and a type no view contains yields nothing
        self.assertEqual([speech.id], ids(tf, iter(['speech'])))
        self.assertEqual([], ids(AnnotationTypes.TimePoint))

    def test_anchor_point_from_view_level_default(self):
        # TimePoints that share one `timePoint` get it factored out into the
        # view's `contains` on serialization
        mmif_obj = Mmif(validate=False)
        view = mmif_obj.new_view()
        view.new_contain(AnnotationTypes.TimePoint, timeUnit='milliseconds')
        for i in range(2):
            view.new_annotation(AnnotationTypes.TimePoint, aid=f'tp_{i}',
                                timePoint=1500, label=f'l{i}')
        reloaded = Mmif(mmif_obj.serialize(), validate=False)
        tp = reloaded[f'{view.id}:tp_0']
        self.assertNotIn('timePoint', tp.properties)
        self.assertEqual(1500, reloaded.get_start(tp))
        self.assertEqual(1500, reloaded.get_end(tp))

    def test_get_annotations_between_time(self):
        token_type = "http://vocab.lappsgrid.org/Token"
        # Below tokens are obtained by 'jq' in CLI using command:
        # jq '[
        # .views[3].annotations |
        # .[] |
        # select(."@type"=="http://vocab.lappsgrid.org/Token")] |
        # sort_by(.properties.id | ltrimstr("t") | tonumber) |
        # map(.properties.word)' <examples>.json
        tokens_in_order = ["Hello",
                           ",",
                           "this",
                           "is",
                           "Jim",
                           "Lehrer",
                           "with",
                           "the",
                           "NewsHour",
                           "on",
                           "PBS",
                           ".",
                           "In",
                           "the",
                           "nineteen",
                           "eighties",
                           ",",
                           "barking",
                           "dogs",
                           "have",
                           "increasingly",
                           "become",
                           "a",
                           "problem",
                           "in",
                           "urban",
                           "areas",
                           "."]
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])

        # Test case 1: All token annotations are selected
        selected_token_anns = [ann for ann in mmif_obj.get_annotations_between_time(0, 22000) if ann.is_type(token_type)]
        self.assertEqual(28, len(selected_token_anns))
        for i, ann in enumerate(selected_token_anns):
            self.assertEqual(tokens_in_order[i], ann.get_property("word"))

        # Test case 2: No token annotation are selected; v1:s1 starts at 0,
        # the range start, so it is among the five
        # (query times in seconds are deprecated, so they warn)
        with self.assertWarns(DeprecationWarning):
            selected_token_anns = list(mmif_obj.get_annotations_between_time(0, 5, time_unit="seconds"))
        self.assertEqual(5, len(list(selected_token_anns)))
        for ann in selected_token_anns:
            self.assertFalse(ann.is_type(token_type))

        # Test case 3(a): Partial tokens are selected (involve partial overlap)
        with self.assertWarns(DeprecationWarning):
            selected_token_anns = list(mmif_obj.get_annotations_between_time(7, 10, time_unit="seconds",
                                                                             at_types=['http://vocab.lappsgrid.org/Token']))
        self.assertEqual(tokens_in_order[3:9], [ann.get_property("word") for ann in selected_token_anns])

        # Test case 3(b): Partial tokens are selected (only full overlap)
        selected_token_anns = mmif_obj.get_annotations_between_time(11500, 14600, 
                                                                    at_types=['http://vocab.lappsgrid.org/Token'])
        self.assertEqual(tokens_in_order[12:17], [ann.get_property("word") for ann in selected_token_anns])

    def test_add_document(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        med_obj = Document(FRACTIONAL_EXAMPLES['doc_only'])
        mmif_obj.add_document(med_obj)
        try:
            mmif_obj.add_document(med_obj)
            self.fail("didn't raise exception on duplicate ID add")
        except KeyError:
            pass
        try:
            mmif_obj.add_document(med_obj, overwrite=True)
        except KeyError:
            self.fail("raised exception on duplicate ID add when overwrite was set to True")

    def test_empty_source_mmif(self):
        mmif_obj = Mmif(validate=False)
        med_obj = Document(FRACTIONAL_EXAMPLES['doc_only'])
        mmif_obj.add_document(med_obj)
        Mmif.validate(str(mmif_obj))

    def test_add_view(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        view_obj = View()
        view_obj.id = 'v400'
        mmif_obj.add_view(view_obj)
        try:
            mmif_obj.add_view(view_obj)
            self.fail("didn't raise exception on duplicate ID add")
        except KeyError:
            pass
        try:
            mmif_obj.add_view(view_obj, overwrite=True)
        except KeyError:
            self.fail("raised exception on duplicate ID add when overwrite was set to True")
    
    def test_eq_checking_order(self):
        mmif1 = Mmif(MMIF_EXAMPLES['everything'])
        mmif2 = Mmif(MMIF_EXAMPLES['everything'])
        view1 = View()
        view1.id = 'v99'
        view2 = View()
        view2.id = 'v98'
        mmif1.add_view(view1)
        mmif1.add_view(view2)
        mmif2.add_view(view2)
        mmif2.add_view(view1)
        self.assertFalse(mmif1 == mmif2)

        mmif3 = Mmif(MMIF_EXAMPLES['everything'])
        mmif4 = Mmif(MMIF_EXAMPLES['everything'])
        mmif3.add_view(view1)
        mmif3.add_view(view2)
        mmif4.add_view(view1)
        mmif4.add_view(view2)
        self.assertTrue(mmif3 == mmif4)

    def test_eq_basic(self):
        """Test basic equality comparison (issue #311)"""
        minimal_mmif = '''
        {
          "metadata": {
            "mmif": "http://mmif.clams.ai/1.0.0"
          },
          "documents": [
            {
              "@type": "http://mmif.clams.ai/vocabulary/VideoDocument/v1",
              "properties": {
                "mime": "video",
                "id": "d1",
                "location": "file:///test.mp4"
              }
            }
          ],
          "views": []
        }'''
        m1 = Mmif(minimal_mmif)
        m2 = Mmif(minimal_mmif)
        self.assertTrue(m1 == m2)

    def test_eq_with_different_documents(self):
        """Test inequality when documents differ (issue #311)"""
        mmif1_str = '''
        {
          "metadata": {"mmif": "http://mmif.clams.ai/1.0.0"},
          "documents": [{"@type": "http://mmif.clams.ai/vocabulary/VideoDocument/v1",
                         "properties": {"mime": "video", "id": "d1", "location": "file:///test1.mp4"}}],
          "views": []
        }'''
        mmif2_str = mmif1_str.replace("d1", "d2")
        m1 = Mmif(mmif1_str)
        m2 = Mmif(mmif2_str)
        self.assertFalse(m1 == m2)

    def test_eq_ignores_contextual_attributes(self):
        """Test that contextual attributes (timestamps) are ignored in equality comparison (issue #311)"""
        from datetime import datetime, timedelta
        mmif_str = '''
        {
          "metadata": {"mmif": "http://mmif.clams.ai/1.0.0"},
          "documents": [{"@type": "http://mmif.clams.ai/vocabulary/VideoDocument/v1",
                         "properties": {"mime": "video", "id": "d1", "location": "file:///test.mp4"}}],
          "views": [{"id": "v1", "metadata": {"app": "http://mmif.clams.ai/apps/test/1.0", "contains": {}}, "annotations": []}]
        }'''
        m1 = Mmif(mmif_str)
        m2 = Mmif(mmif_str)
        # Set different timestamps
        m1.views.get('v1').metadata.timestamp = datetime.now()
        m2.views.get('v1').metadata.timestamp = datetime.now() + timedelta(seconds=10)
        self.assertEqual(m1, m2)

    def test___getitem__(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.assertIsInstance(mmif_obj['m1'], Document)
        self.assertIsInstance(mmif_obj['v5'], View)
        self.assertIsInstance(mmif_obj['v5:bb1'], Annotation)
        with self.assertRaises(KeyError):
            _ = mmif_obj['asdf']
        a_view = View()
        a_view.id = 'm1'
        with self.assertRaises(KeyError):
            mmif_obj.add_view(a_view)

    def test___contains__(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.assertTrue('views' in mmif_obj)
        self.assertTrue('v5' in mmif_obj)
        self.assertFalse('v432402' in mmif_obj)
    
    def test_timestamp_uses_utc_with_z_suffix(self):
        """Test that timestamps are in UTC with 'Z' suffix to avoid ambiguity"""
        from datetime import timezone
        mmif_obj = Mmif(validate=False)

        new_view = mmif_obj.new_view()
        new_view.metadata.app = "http://test.app"

        # Verify the timestamp is timezone-aware and uses UTC
        self.assertIsNotNone(new_view.metadata.timestamp)
        self.assertIsNotNone(new_view.metadata.timestamp.tzinfo)
        self.assertEqual(new_view.metadata.timestamp.tzinfo, timezone.utc)

        # Verify serialization uses 'Z' suffix instead of '+00:00'
        serialized = json.loads(mmif_obj.serialize())
        ts = serialized['views'][0]['metadata']['timestamp']
        self.assertTrue(ts.endswith('Z'))
        self.assertNotIn('+00:00', ts)

    def test_get_anchor_point(self):
        mmif = Mmif(validate=False)
        v1 = mmif.new_view()
        v2 = mmif.new_view()
        tps = []
        tf2_targets_with_vid = []
        for timepoint in range(5):
            tp = v1.new_annotation(AnnotationTypes.TimePoint, timePoint=timepoint)
            tps.append(tp)
            tf2_targets_with_vid.append(f"{tp.id}")
        # tf1 used to be here and was used when long_id was less forced
        tf2 = v2.new_annotation(AnnotationTypes.TimeFrame, targets=tf2_targets_with_vid)
        tf3 = v2.new_annotation(AnnotationTypes.TimeFrame, start=100, end=200)
        self.assertEqual(mmif.get_start(tf3), 100)
        self.assertEqual(mmif.get_end(tf3), 200)
        self.assertEqual(mmif._get_linear_anchor_point(tf3, start=True), 100)
        self.assertEqual(mmif._get_linear_anchor_point(tf3, start=False), 200)
        self.assertEqual(mmif._get_linear_anchor_point(tf2, start=True), 0)
        self.assertEqual(mmif._get_linear_anchor_point(tf2, start=False), 4)
        self.assertEqual(mmif._get_linear_anchor_point(mmif[tf2_targets_with_vid[0]], start=True), 0)
        self.assertEqual(mmif._get_linear_anchor_point(mmif[tf2_targets_with_vid[-1]], start=False), 4)
        self.assertEqual(mmif._get_linear_anchor_point(tps[0], start=True), 0)
        self.assertEqual(mmif._get_linear_anchor_point(tps[-1], start=False), 4)
        non_region_ann = v2.new_annotation(AnnotationTypes.Alignment)
        with self.assertRaises(ValueError):
            _ = mmif._get_linear_anchor_point(non_region_ann, start=True)
    
    def test_cannot_get_anchor_point(self):
        # when an annotation has ambiguous anchors (for example, `targets`
        # and `start`/`end` properties exist together) getting an anchor 
        # point is impossbiel 
        mmif = Mmif(validate=False)
        v1 = mmif.new_view()
        spoint = random.randint(0, 10000)
        epoint = random.randint(spoint, 10000 + spoint)
        tps = v1.new_annotation(AnnotationTypes.TimePoint, timePoint=spoint)
        tpe = v1.new_annotation(AnnotationTypes.TimePoint, timePoint=epoint)
        tf = v1.new_annotation(AnnotationTypes.TimeFrame, targets=[tps.id, tpe.id], start=spoint, end=epoint)
        with self.assertRaises(ValueError):
            _ = mmif.get_start(tf)
        with self.assertRaises(ValueError):
            _ = mmif.get_end(tf)
        with self.assertRaises(ValueError):
            _ = mmif._get_linear_anchor_point(tf, start=True)
        with self.assertRaises(ValueError):
            _ = mmif._get_linear_anchor_point(tf, start=False)
        # in fact, MMIF should not allow de-/serialization of such ambiguous annotations
        with self.assertRaises(ValueError):
            _ = Mmif(mmif.serialize(), validate=False)
        
        

class TestMmifObject(unittest.TestCase):

    def setUp(self) -> None:
        ...

    def test_load_json_on_str(self):
        self.assertTrue("_type" in MmifObject._load_json('{ "@type": "some_type", "@value": "some_value"}').keys())
        self.assertTrue("_value" in MmifObject._load_json('{ "@type": "some_type", "@value": "some_value"}').keys())

    def test_load_json_on_dict(self):
        json_dict = json.loads('{ "@type": "some_type", "@value": "some_value"}')
        self.assertTrue("_type" in MmifObject._load_json(json_dict.copy()).keys())
        self.assertTrue("_value" in MmifObject._load_json(json_dict.copy()).keys())

    def test_load_json_on_other(self):
        try:
            MmifObject._load_json(123)
            self.fail()
        except TypeError:
            pass

    def test_under_at_swap(self):
        text = Text()
        text.value = "asdf"
        text.lang = "en"
        self.assertTrue(hasattr(text, '_value'))
        self.assertTrue(hasattr(text, '_language'))
        plain_json = json.loads(text.serialize())
        self.assertIn('@value', plain_json.keys())
        self.assertIn('@language', plain_json.keys())

    def test_serialize_unnamed_attributes_none(self):
        obj = MmifObject()
        obj._unnamed_attributes = None
        self.assertIsInstance(obj.serialize(), str)

    def test_set_additional_property_undeclared(self):
        metadata = ViewMetadata()
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            metadata.set_additional_property('someExtra', 1)
        self.assertEqual(metadata._unnamed_attributes['someExtra'], 1)
        self.assertEqual(metadata.get('someExtra'), 1)

    def test_set_additional_property_declared(self):
        # a declared key goes to the attribute, never to the side dict
        metadata = ViewMetadata()
        with self.assertWarns(UserWarning):
            metadata.set_additional_property('appTags', ['A', 'B'])
        self.assertEqual(metadata.appTags, ['A', 'B'])
        self.assertEqual(metadata.get('appTags'), ['A', 'B'])
        self.assertNotIn('appTags', metadata._unnamed_attributes)
        # the value is converted to the declared attribute class
        with self.assertWarns(UserWarning):
            metadata.set_additional_property(
                'error', {'message': 'm', 'stackTrace': 't'})
        self.assertIsInstance(metadata.error, ErrorDict)

    def test_set_additional_property_at_prefix(self):
        class WithLdAttribute(MmifObject):
            def __init__(self, *args):
                self._value = ''
                super().__init__(*args)

        obj = WithLdAttribute()
        with self.assertWarns(UserWarning):
            obj.set_additional_property('@value', 'v')
        self.assertEqual(obj._value, 'v')
        self.assertNotIn('@value', obj._unnamed_attributes)

    def test_set_additional_property_disallowed(self):
        # classes without additional properties refuse every key,
        # pointing to item assignment for declared ones
        text = Text()
        with self.assertRaisesRegex(AttributeError, 'declared attribute'):
            text.set_additional_property('@value', 'v')
        with self.assertRaises(AttributeError) as cm:
            text.set_additional_property('someExtra', 'v')
        self.assertNotIn('declared attribute', str(cm.exception))
        self.assertEqual(text.value, '')

    def test_set_additional_property_reserved(self):
        metadata = ViewMetadata()
        for name in ('reserved_names', '_unnamed_attributes'):
            with self.assertRaises(KeyError):
                metadata.set_additional_property(name, None)


class TestDeprecations(unittest.TestCase):

    def setUp(self) -> None:
        self.mmif = Mmif(MMIF_EXAMPLES['everything'])
        self.view = self.mmif.new_view()
        self.view.metadata.app = tester_appname
        for start in (0, 5):
            self.view.new_annotation(AnnotationTypes.TimeFrame, start=start,
                                     end=start + 1, label='bars')

    def _assert_silent(self, func, *args, **kwargs):
        with warnings.catch_warnings():
            warnings.simplefilter('error', FutureWarning)
            warnings.simplefilter('error', DeprecationWarning)
            return func(*args, **kwargs)

    def test_serialize_warns_when_it_writes_records(self):
        self.mmif.documents[0].add_property('author', 'me')
        with self.assertWarnsRegex(FutureWarning, 'set_producer'):
            self.mmif.serialize()

    def test_serialize_is_silent_without_records(self):
        self._assert_silent(self.mmif.serialize)
        self._assert_silent(self.mmif.serialize, sanitize=True)

    def test_str_and_eq_warn_when_they_write_records(self):
        self.mmif.documents[0].add_property('author', 'me')
        with self.assertWarns(FutureWarning):
            str(self.mmif)
        with self.assertWarns(FutureWarning):
            self.assertTrue(self.mmif == self.mmif)

    def test_write_mode_is_silent(self):
        self.mmif.documents[0].add_property('author', 'me')
        signature = View()
        signature.metadata.app = tester_appname
        with self.mmif.set_producer(signature):
            self._assert_silent(self.mmif.serialize)

    def test_serialize_keywords_warn(self):
        for name in ('autogenerate_capital_annotations', 'factor_out_shared_properties'):
            for value in (True, False):
                with self.assertWarnsRegex(DeprecationWarning, name):
                    self.mmif.serialize(**{name: value})

    def test_serialize_keyword_false_is_honored(self):
        self.mmif.documents[0].add_property('author', 'me')
        with self.assertWarns(DeprecationWarning):
            self.assertNotIn('"author"', self.mmif.serialize(
                autogenerate_capital_annotations=False))

    def test_factor_out_method_warns_and_changes_the_object(self):
        with self.assertWarnsRegex(DeprecationWarning, 'set_producer'):
            self.mmif.factor_out_shared_properties()
        contain = self.view.metadata.contains.get(AnnotationTypes.TimeFrame)
        self.assertEqual('bars', contain['label'])
        self.assertNotIn('label', self.view.annotations[0].properties)

    def test_sanitize_method_warns_and_changes_the_object(self):
        self.view.new_contain(AnnotationTypes.Region)
        with self.assertWarnsRegex(DeprecationWarning, 'sanitize=True'):
            self.mmif.sanitize()
        self.assertNotIn(AnnotationTypes.Region, self.view.metadata.contains)

    def test_generate_capital_annotations_warns_and_changes_the_object(self):
        self.mmif.documents[0].add_property('author', 'me')
        with self.assertWarnsRegex(DeprecationWarning, 'set_producer'):
            self.mmif.generate_capital_annotations()
        # the record goes to an earlier view that annotates the document
        records = [ann for view in self.mmif.views
                   for ann in view.get_annotations(AnnotationTypes.Annotation, author='me')]
        self.assertEqual(1, len(records))


class TestProducerContext(unittest.TestCase):

    app = 'http://apps.clams.ai/tester/v1'

    def setUp(self) -> None:
        self.mmif = Mmif(MMIF_EXAMPLES['everything'])
        self.earlier = {v.id: json.loads(v.serialize()) for v in self.mmif.views}
        self.first_doc = self.mmif.documents[0]
        self.signature = View()
        self.signature.metadata.app = self.app
        self.signature.metadata.add_parameter('p', 'v')

    def _new_view(self):
        view = self.mmif.new_view()
        view.metadata.app = self.app
        return view

    def _new_contentful_view(self):
        view = self._new_view()
        view.new_annotation(AnnotationTypes.TimeFrame, start=0, end=1)
        return view

    def _run_views(self, output):
        return [v for v in json.loads(output)['views']
                if v['id'] not in self.earlier]

    def _records(self, view_out):
        return [a['properties'] for a in view_out['annotations']
                if a['@type'] == str(AnnotationTypes.Annotation)]

    def test_earlier_views_serialize_unchanged(self):
        # an earlier view with factorable values stays as it is
        earlier = self._new_view()
        for start in (0, 5):
            earlier.new_annotation(AnnotationTypes.TimeFrame, start=start,
                                   end=start + 1, label='bars')
        self.earlier[earlier.id] = json.loads(earlier.serialize())
        with self.mmif.set_producer(self.signature):
            self._new_contentful_view()
            output = self.mmif.serialize()
        views_out = {v['id']: v for v in json.loads(output)['views']}
        for view_id, view_out in self.earlier.items():
            self.assertEqual(view_out, views_out[view_id])

    def test_run_views_are_finalized_in_output_only(self):
        with self.mmif.set_producer(self.signature):
            view = self._new_view()
            view.new_contain(AnnotationTypes.Region)
            for start in (0, 5):
                view.new_annotation(AnnotationTypes.TimeFrame, start=start,
                                    end=start + 1, label='bars')
            output = self.mmif.serialize()
        contains = self._run_views(output)[0]['metadata']['contains']
        self.assertEqual('bars', contains[str(AnnotationTypes.TimeFrame)]['label'])
        self.assertNotIn(str(AnnotationTypes.Region), contains)
        self.assertEqual(2, len(view.annotations))
        self.assertEqual('bars', view.annotations[0].properties['label'])

    def test_pending_on_entry_is_not_recorded(self):
        self.first_doc.add_property('fps', 30)
        with self.mmif.set_producer(self.signature):
            self._new_contentful_view()
            self.first_doc.add_property('fps', 30)
            self.first_doc.add_property('author', 'me')
            output = self.mmif.serialize()
        records = self._records(self._run_views(output)[0])
        self.assertEqual(1, len(records))
        self.assertEqual('me', records[0]['author'])
        self.assertNotIn('fps', records[0])

    def test_recorded_value_is_not_recorded_again(self):
        with self.mmif.set_producer(self.signature):
            view = self._new_view()
            view.new_annotation(AnnotationTypes.Annotation, author='me',
                                document=self.first_doc.id)
            self.first_doc.add_property('author', 'me')
            output = self.mmif.serialize()
        self.assertEqual(1, len(self._records(self._run_views(output)[0])))

    def test_records_go_to_last_run_view(self):
        with self.mmif.set_producer(self.signature):
            first = self._new_contentful_view()
            last = self._new_contentful_view()
            self.first_doc.add_property('author', 'me')
            output = self.mmif.serialize()
        views_out = {v['id']: v for v in self._run_views(output)}
        self.assertEqual([], self._records(views_out[first.id]))
        self.assertEqual(1, len(self._records(views_out[last.id])))

    def test_records_go_to_signed_view_without_run_views(self):
        with self.mmif.set_producer(self.signature):
            self.first_doc.add_property('author', 'me')
            output = self.mmif.serialize(sanitize=True)
        run_views = self._run_views(output)
        self.assertEqual(1, len(run_views))
        self.assertEqual(self.app, run_views[0]['metadata']['app'])
        self.assertEqual({'p': 'v'}, run_views[0]['metadata']['parameters'])
        self.assertEqual('me', Mmif(output)[self.first_doc.id].get_property('author'))
        self.assertEqual(len(self.earlier), len(self.mmif.views))

    def test_records_in_place_for_document_of_the_run(self):
        with self.mmif.set_producer(self.signature):
            view = self._new_view()
            document = view.new_textdocument(text='new text')
            document.add_property('author', 'me')
            output = self.mmif.serialize()
        view_out = self._run_views(output)[0]
        self.assertEqual([], self._records(view_out))
        self.assertEqual('me', view_out['annotations'][0]['properties']['author'])

    def test_pending_on_document_in_earlier_view(self):
        view_doc = self.mmif['v4:td1']
        view_doc.add_property('author', 'me')
        with self.mmif.set_producer(self.signature):
            self._new_contentful_view()
            view_doc.add_property('publisher', 'they')
            output = self.mmif.serialize(sanitize=True)
        records = self._records(self._run_views(output)[0])
        self.assertEqual(1, len(records))
        self.assertEqual('v4:td1', records[0]['document'])
        self.assertEqual('they', records[0]['publisher'])
        self.assertNotIn('author', records[0])

    def test_app_set_error_view_is_kept_and_not_a_record_target(self):
        with self.mmif.set_producer(self.signature):
            view = self._new_contentful_view()
            errored = self._new_view()
            errored.set_error('boom', 'trace')
            self.first_doc.add_property('author', 'me')
            output = self.mmif.serialize(sanitize=True)
        views_out = {v['id']: v for v in self._run_views(output)}
        self.assertEqual({view.id, errored.id}, set(views_out))
        self.assertEqual('boom', views_out[errored.id]['metadata']['error']['message'])
        self.assertEqual([], views_out[errored.id]['annotations'])
        self.assertEqual(1, len(self._records(views_out[view.id])))

    def test_records_and_warnings_get_separate_signed_views(self):
        with self.mmif.set_producer(self.signature) as producer:
            self.first_doc.add_property('author', 'me')
            producer.add_warnings(UserWarning('w'))
            output = self.mmif.serialize(sanitize=True)
        run_views = self._run_views(output)
        self.assertEqual(2, len(run_views))
        self.assertNotEqual(run_views[0]['id'], run_views[1]['id'])
        self.assertEqual([self.app] * 2, [v['metadata']['app'] for v in run_views])
        self.assertEqual(1, len(self._records(run_views[0])))
        self.assertEqual(['UserWarning: w'], run_views[1]['metadata']['warnings'])

    def test_signed_view_id_skips_existing_ids(self):
        mmif_obj = Mmif(validate=False)
        doc = Document()
        doc.at_type = DocumentTypes.TextDocument
        doc.id = 'd1'
        doc.location = 'file:///d1.txt'
        mmif_obj.add_document(doc)
        for view_id in ('v_0', 'v_2'):
            view = View()
            view.id = view_id
            view.metadata.app = self.app
            mmif_obj.add_view(view)
        with mmif_obj.set_producer(self.signature):
            doc.add_property('author', 'me')
            output = mmif_obj.serialize(sanitize=True)
        ids = [v['id'] for v in json.loads(output)['views']]
        self.assertEqual(['v_0', 'v_2', 'v_3'], ids)

    def test_empty_run_writes_one_warnings_view(self):
        with self.mmif.set_producer(self.signature):
            self._new_view()
            output = self.mmif.serialize(sanitize=True)
        run_views = self._run_views(output)
        self.assertEqual(1, len(run_views))
        self.assertEqual(self.app, run_views[0]['metadata']['app'])
        self.assertIn('EmptyOutputWarning', run_views[0]['metadata']['warnings'][0])

    def test_empty_views_are_dropped_from_output(self):
        with self.mmif.set_producer(self.signature):
            empty = self._new_view()
            view = self._new_contentful_view()
            output = self.mmif.serialize()
        self.assertEqual([view.id], [v['id'] for v in self._run_views(output)])
        self.assertIn(empty.id, self.mmif.views)

    def test_warnings_go_to_one_signed_view(self):
        with self.mmif.set_producer(self.signature) as producer:
            self._new_contentful_view()
            producer.add_warnings(UserWarning('first'))
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                warnings.warn('second', UserWarning)
            producer.add_warnings(*caught)
            output = self.mmif.serialize(sanitize=True)
        run_views = self._run_views(output)
        self.assertEqual(2, len(run_views))
        self.assertEqual(['UserWarning: first', 'UserWarning: second'],
                         run_views[1]['metadata']['warnings'])
        self.assertEqual(self.app, run_views[1]['metadata']['app'])

    def test_run_views_share_one_run_id(self):
        with self.mmif.set_producer(self.signature) as producer:
            first_view = self._new_contentful_view()
            self._new_contentful_view()
            producer.add_warnings(UserWarning('w'))
            first = self.mmif.serialize()
            self.assertEqual(first, self.mmif.serialize())
            without_context = self.mmif.serialize(include_context=False)
        run_views = self._run_views(first)
        self.assertEqual(3, len(run_views))
        self.assertEqual(1, len({v['metadata']['timestamp'] for v in run_views}))
        # the run ID comes from the first view of the run
        self.assertEqual(json.loads(first_view.serialize())['metadata']['timestamp'],
                         run_views[0]['metadata']['timestamp'])
        self.assertNotIn('timestamp', self._run_views(without_context)[0]['metadata'])

    def test_view_metadata_goes_to_every_run_view(self):
        with self.mmif.set_producer(self.signature) as producer:
            self._new_contentful_view()
            producer.add_warnings(UserWarning('w'))
            producer.set_view_metadata('appProfiling', {'runningTime': '1s'})
            output = self.mmif.serialize()
        for view_out in self._run_views(output):
            self.assertEqual({'runningTime': '1s'}, view_out['metadata']['appProfiling'])

    def test_leaving_the_block_turns_the_mode_off(self):
        with self.mmif.set_producer(self.signature):
            empty = self._new_view()
            self.assertNotIn(empty.id, [v['id'] for v in
                                        json.loads(self.mmif.serialize())['views']])
        self.assertIsNone(self.mmif._producer)
        self.assertIn(empty.id, [v['id'] for v in
                                 json.loads(self.mmif.serialize())['views']])

    def test_exception_propagates_and_turns_the_mode_off(self):
        with self.assertRaises(ValueError):
            with self.mmif.set_producer(self.signature):
                raise ValueError('boom')
        self.assertIsNone(self.mmif._producer)

    def test_set_without_with_turns_the_mode_on(self):
        self.mmif.set_producer(self.signature)
        self.assertIsNotNone(self.mmif._producer)

    def test_copy_has_no_producer_set(self):
        with self.mmif.set_producer(self.signature):
            copied = Mmif(self.mmif.serialize())
            self.assertIsNone(copied._producer)

    def test_setting_twice_is_refused(self):
        with self.mmif.set_producer(self.signature):
            with self.assertRaises(RuntimeError):
                self.mmif.set_producer(self.signature)
        with self.mmif.set_producer(self.signature):
            pass


class TestGetItem(unittest.TestCase):

    def setUp(self) -> None:
        self.mmif_obj = Mmif(MMIF_EXAMPLES['everything'])

    def test_mmif_getitem_document(self):
        try:
            m1 = self.mmif_obj['m1']
            self.assertIs(m1, self.mmif_obj.documents.get('m1'))
        except TypeError:
            self.fail("__getitem__ not implemented")
        except KeyError:
            self.fail("didn't get document 'm1'")

    def test_mmif_getitem_view(self):
        try:
            v1 = self.mmif_obj['v1']
            self.assertIs(v1, self.mmif_obj.views.get('v1'))
        except TypeError:
            self.fail("__getitem__ not implemented")
        except KeyError:
            self.fail("didn't get view 'v1'")

    def test_mmif_getitem_annotation(self):
        try:
            v1_bb1 = self.mmif_obj['v5:bb1']
            self.assertIs(v1_bb1, self.mmif_obj.views.get('v5').annotations.get('v5:bb1'))
        except TypeError:
            self.fail("__getitem__ not implemented")
        except KeyError:
            self.fail("didn't get annotation 'v5:bb1'")

    def test_mmif_fail_getitem_toplevel(self):
        try:
            _ = self.mmif_obj['v500']
            self.fail("didn't raise exception on bad getitem")
        except KeyError:
            pass

    def test_mmif_fail_getitem_annotation_no_view(self):
        try:
            _ = self.mmif_obj['v59:s1']
            self.fail("didn't raise exception on annotation getitem on bad view")
        except KeyError:
            pass

    def test_mmif_fail_getitem_no_annotation(self):
        try:
            _ = self.mmif_obj['v1:bb1']
            self.fail("didn't raise exception on bad annotation getitem")
        except KeyError:
            pass

    def test_view_getitem(self):
        try:
            s1 = self.mmif_obj['v1:s1']
            self.assertIs(s1, self.mmif_obj.get_view_by_id('v1').get_annotation_by_id('v1:s1'))
        except TypeError:
            self.fail("__getitem__ not implemented")
        except KeyError:
            self.fail("didn't get annotation 's1'")


class TestView(unittest.TestCase):

    def setUp(self) -> None:
        self.mmif_examples_json = {k: json.loads(v) for k, v in MMIF_EXAMPLES.items()}
        self.view_json = self.mmif_examples_json['everything']['views'][0]
        self.view_obj = View(self.view_json)
        self.maxDiff = None

    def test_init(self):
        view_from_json = View(self.view_json)
        view_from_str = View(json.dumps(self.view_json))
        view_from_bytes = View(json.dumps(self.view_json).encode('utf-8'))
        self.assertEqual(view_from_str, view_from_json)
        self.assertEqual(view_from_str, view_from_bytes)
        self.assertEqual(json.loads(view_from_json.serialize()), json.loads(view_from_str.serialize()))
        self.assertEqual(json.loads(view_from_bytes.serialize()), json.loads(view_from_str.serialize()))

    def test_annotation_order_preserved(self):
        view_serial = self.view_obj.serialize()
        for original, new in zip(self.view_json['annotations'],
                                 json.loads(view_serial)['annotations']):

            o = original['properties']['id']
            n = new['properties']['id']
            # TODO (krim @ 6/29/25): stopgap to handle "old" MMIF (<1.1.x) with short IDs
            short_id_len = min(len(o), len(n))
            o = o[-short_id_len:]
            n = n[-short_id_len:]
            assert o == n, f"{o} is not {n}"

    def test_view_metadata(self):
        vmeta = ViewMetadata()
        vmeta['app'] = 'fdsa'
        vmeta['random_key'] = 'random_value'
        serialized = vmeta.serialize()
        deserialized = ViewMetadata(serialized)
        self.assertEqual(vmeta, deserialized)

    def test_view_parameters(self):
        vmeta = ViewMetadata()
        vmeta.add_parameter('pretty', str(False))
        self.assertEqual(len(vmeta.parameters), 1)
        self.assertEqual(vmeta.get_parameter('pretty'), str(False))
        with pytest.raises(KeyError):
            vmeta.get_parameter('not_exist')
            
    def test_view_configuration(self):
        vmeta = ViewMetadata()
        vmeta.add_app_configuration('pretty', False)
        self.assertEqual(len(vmeta.appConfiguration), 1)
        self.assertEqual(vmeta.get_app_configuration('pretty'), False)
        with pytest.raises(KeyError):
            vmeta.get_app_configuration('not_exist')

    def test_view_parameters_batch_adding(self):
        vmeta = ViewMetadata()
        vmeta.add_parameters(pretty=str(True), validate=str(False))
        self.assertEqual(len(vmeta.parameters), 2)
        vmeta = ViewMetadata()
        vmeta.add_parameters(**{'pretty': str(True), 'validate': str(False)})
        self.assertEqual(len(vmeta.parameters), 2)

    def test_add_warning(self):
        vmeta = ViewMetadata()
        w1 = Warning('first_warning')
        w2 = UserWarning('second warning')
        vmeta.add_warnings(w1, w2)
        self.assertEqual(len(vmeta.warnings), 2)
        for warning in vmeta.warnings:
            self.assertTrue(isinstance(warning, str))
            self.assertTrue('warning' in warning.lower())

    def test_new_contain(self):
        # can add by str at_type
        self.view_obj.new_contain("http://vocab.lappsgrid.org/Token")
        # can add by obj at_type
        self.view_obj.new_contain(AnnotationTypes.TimePoint)
        # can add details (to a type not yet in the view); a deprecated
        # property spelling is stored under the canonical name
        contain = View().new_contain(AnnotationTypes.TimeFrame, **{"frameType": "speech"})
        self.assertEqual({"label": "speech"}, dict(contain.items()))
        with pytest.raises(ValueError):
            # empty at_type is not allowed
            self.view_obj.new_contain("")

    def test_new_contain_merges_into_existing_type(self):
        view = View()
        ann = view.new_annotation(AnnotationTypes.TimeFrame, start=0, end=1)
        contain = view.new_contain(AnnotationTypes.TimeFrame, document='d1', timeUnit='ms')
        self.assertEqual('d1', contain['document'])
        self.assertEqual('d1', ann.get_property('document'))
        # the last write wins, and spellings are canonicalized
        view.new_contain(AnnotationTypes.TimeFrame, **{'document': 'd2', 'frameType': 'bars'})
        merged = view.metadata.contains[AnnotationTypes.TimeFrame]
        self.assertEqual({'document': 'd2', 'timeUnit': 'ms', 'label': 'bars'}, dict(merged.items()))
        
    def test_add_annotation(self):
        anno_obj = Annotation(self.mmif_examples_json['everything']['views'][6]['annotations'][2])
        old_len = len(self.view_obj.annotations)
        self.view_obj.add_annotation(anno_obj)  # raise exception if this fails
        self.assertEqual(old_len+1, len(self.view_obj.annotations))
        self.assertIn('http://vocab.lappsgrid.org/NamedEntity', self.view_obj.metadata.contains)
        # an added annotation picks up the view-level defaults of its type
        # (as ephemeral properties, not as its own) ...
        tf = Annotation({'@type': str(AnnotationTypes.TimeFrame), 'properties': {'id': 'tf_x', 'start': 0, 'end': 1}})
        self.view_obj.add_annotation(tf)
        self.assertEqual('m1', tf.get_property('document'))
        self.assertNotIn('document', list(tf.properties))
        # ... under canonical names, however the view spelled them
        v = View()
        v.new_contain(AnnotationTypes.TimeFrame, frameType='speech')
        tf = v.add_annotation(Annotation({'@type': str(AnnotationTypes.TimeFrame),
                                          'properties': {'id': 'tf_1', 'start': 0, 'end': 1}}))
        self.assertEqual('speech', tf.get_property('label'))
        self.assertEqual('speech', tf.get_property('frameType'))
        _ = self.view_obj.serialize()  # raise exception if this fails
        self.view_obj.new_annotation(AnnotationTypes.TimePoint)
        roundtrip = View(json.loads(self.view_obj.serialize()))
        self.assertEqual(roundtrip, self.view_obj)

    def test_new_annotation(self):
        self.view_obj.new_annotation('Relation', 'relation1')
        self.assertIn('Relation', self.view_obj.metadata.contains)
        a1 = self.view_obj.new_annotation('TimeFrame')
        a2 = self.view_obj.new_annotation('TimeFrame')
        self.assertNotEqual(a1.id, a2.id)
        self.assertEqual(a1.id.rsplit('_', 1)[0], a2.id.rsplit('_', 1)[0])
        a3 = self.view_obj.new_annotation('TimeFrame', label='speech', start=100, end=500)
        self.assertEqual(4, len(a3.properties))

    def test_new_textdocument(self):
        english_text = 'new document is added to the view.'
        td1 = self.view_obj.new_textdocument(english_text)
        td2 = self.view_obj.new_textdocument('새로운 문서가 추가되었습니다', 'ko')
        self.assertIn(DocumentTypes.TextDocument, self.view_obj.metadata.contains)
        self.assertFalse('parent' in td1)
        self.assertTrue(td1.properties.text_value == td1.text_value)
        self.assertNotEqual(td1.text_language, td2.text_language)
        self.assertEqual(english_text, td1.text_value)
        self.assertEqual(td1, self.view_obj[td1.id])
        td3 = self.view_obj.new_textdocument(english_text, mime='plain/text')
        self.assertEqual(td1.text_value, td3.text_value)
        self.assertEqual(len(td1.properties), len(td3.properties) - 1)

    def test_parent(self):
        mmif_obj = Mmif(self.mmif_examples_json['everything'])
        self.assertTrue(all(anno.parent == v.id for v in mmif_obj.views for anno in mmif_obj[v.id].annotations))
    
    def test_non_existing_parent(self):
        anno_obj = Annotation(FRACTIONAL_EXAMPLES['doc_only'])
        with self.assertRaises(ValueError):
            p = anno_obj.parent
        with self.assertWarns(DeprecationWarning):
            anno_obj.parent = 'v1'

    def test_get_by_id(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        mmif_obj.__getitem__('m1')
        mmif_obj.__getitem__('v4:td1')
        with self.assertRaises(KeyError):
            mmif_obj.__getitem__('m55')
        with self.assertRaises(KeyError):
            mmif_obj.__getitem__('v1:td1')
        view_obj = mmif_obj.__getitem__('v4')
        td1 = view_obj.__getitem__('v4:td1')
        self.assertEqual(td1.properties.mime, 'text/plain')
        a1 = view_obj.__getitem__('v4:a1')
        self.assertEqual(a1.at_type, AnnotationTypes.Alignment)
        with self.assertRaises(KeyError):
            view_obj.__getitem__('completely-unlikely-annotation-id')

    def test_get_annotations(self):
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        # simple search by at_type
        annotations = list(mmif_obj['v3'].get_annotations(AnnotationTypes.TimeFrame))
        self.assertEqual(len(annotations), 2)
        # simple search fail by at_type
        annotations = list(mmif_obj['v3'].get_annotations(not_existing_attype))
        self.assertEqual(len(annotations), 0)
        # at_type + property
        annotations = list(mmif_obj['v3'].get_annotations(AnnotationTypes.TimeFrame, frameType='speech'))
        self.assertEqual(len(annotations), 1)
        # just property
        annotations = list(mmif_obj['v3'].get_annotations(frameType='speech'))
        self.assertEqual(len(annotations), 1)
        # the same property, asked for by its canonical name
        annotations = list(mmif_obj['v3'].get_annotations(AnnotationTypes.TimeFrame, label='speech'))
        self.assertEqual(len(annotations), 1)
        # at_type + annotation metadata
        annotations = list(mmif_obj['v3'].get_annotations(AnnotationTypes.TimeFrame, timeUnit='milliseconds'))
        self.assertEqual(len(annotations), 2)
        # non-existing annotations
        with pytest.raises(StopIteration):
            annotations = mmif_obj['v3'].get_annotations(AnnotationTypes.TimeFrame, timeUnit='seconds')
            next(annotations)
        
    def test_errordict(self):
        error = ErrorDict({"message": "some message", "stackTrace": "some trace"})
        self.assertIsNotNone(error)
        mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        aview = mmif_obj.new_view()
        ann = Annotation()
        ann.at_type = AnnotationTypes.VideoObject
        ann.id = 'a1'
        aview.add_annotation(ann)
        
        # before error is set
        self.assertTrue("contains" in aview.metadata)
        self.assertEqual(len(aview.metadata.contains), 1)
        self.assertEqual(len(aview.annotations), 1)
        self.assertFalse("error" in aview.metadata)
        
        # after error is set
        aview.set_error("some message", "some trace")
        self.assertEqual(len(aview.annotations), 0)
        self.assertEqual(len(aview.metadata.contains), 0)
        self.assertFalse("contains" in aview.metadata)
        self.assertTrue("error" in aview.metadata)
        self.assertEqual(aview.metadata.error.message, "some message")
        
        # serialize trip
        aview_json = json.loads(aview.serialize())
        self.assertTrue("error" in aview_json['metadata'])
        self.assertFalse("contains" in aview_json['metadata'])
        roundtrip = View(aview_json)
        self.assertTrue("error" in roundtrip.metadata)
        self.assertFalse("contains" in roundtrip.metadata)

    def test_error_to_text(self):
        err_msg = "some message"
        err_trace = "some trace line1\n\ttrace line 2\n\ttrace line 3"
        error = ErrorDict({"message": err_msg, "stackTrace": err_trace})
        mmif_obj = Mmif(validate=False)
        aview = mmif_obj.new_view()
        aview.set_error(err_msg, err_trace)
        self.assertTrue(aview.has_error())
        aview.metadata.error = error
        self.assertTrue(aview.has_error())
        self.assertFalse(aview.has_warnings())
        # assumes the "text" representation of the error contains the message and the trace
        self.assertGreaterEqual(len(aview.metadata.get_error_as_text()), len(err_msg) + len(err_trace))
        self.assertIn(err_msg, aview.metadata.get_error_as_text())
        self.assertIn(err_trace, aview.metadata.get_error_as_text())
        self.assertEqual(aview.metadata.get_error_as_text(), aview.get_error())
        self.assertEqual(1, len(mmif_obj.get_views_with_error()))
        self.assertEqual(aview.id, mmif_obj.get_view_with_error().id)
        self.assertEqual(aview.metadata.get_error_as_text(), mmif_obj.get_last_error())
        
        # and then test for custom error objects
        aview.metadata.error = {'errorName': 'custom error', 'errorDetails': 'some details', 'errorTimestamp': 'now'}
        self.assertTrue(aview.has_error())
        self.assertTrue(isinstance(mmif_obj.get_last_error(), str))
        err_str = 'custom error as a single long string'
        aview.metadata.error = ErrorDict({'message': err_str})
        print(aview.metadata.error)
        self.assertTrue(aview.has_error())
        self.assertTrue(isinstance(mmif_obj.get_last_error(), str))
        self.assertIn(err_str, mmif_obj.get_last_error())
        aview.metadata.error = {}  # no error
        self.assertFalse(aview.has_error())
        with self.assertRaises(KeyError):
            _ = aview.metadata.get_error_as_text()
        self.assertIsNone(aview.get_error())
        self.assertIsNone(mmif_obj.get_last_error())


class TestAnnotation(unittest.TestCase):
    # TODO (angus-lherrou @ 7/27/2020): testing should include validation for required attrs
    #  once that is implemented (issue #23)
    def setUp(self) -> None:
        self.data = {}
        for i, example in MMIF_EXAMPLES.items():
            self.data[i] = {'string': example,
                            'json': json.loads(example),
                            'mmif': Mmif(example),
                            'annotations': [annotation for view in json.loads(example)['views'] for annotation in view['annotations']]}

    def test_annotation_properties_wrapper(self):
        ann_obj = Annotation(self.data['everything']['annotations'][0])
        props_json = self.data['everything']['annotations'][0]['properties']
        # this annotation carries the deprecated `frameType` spelling; the
        # wrapper holds the same properties, under canonical names
        self.assertIn('frameType', props_json)
        self.assertEqual(ann_obj.properties, AnnotationProperties(props_json, ann_obj))
        self.assertNotIn('frameType', list(ann_obj.properties))
        ann_obj.add_property('new_prop', 'new_prop_value')
        self.assertEqual(ann_obj.properties['new_prop'], 'new_prop_value')
        for k in ann_obj.properties.keys():
            self.assertTrue(k is not None)
            self.assertTrue(ann_obj.properties[k] is not None)
        for k, v in ann_obj.properties.items():
            self.assertTrue(k is not None)
            self.assertTrue(v is not None)
            
    def test_annotation_properties(self):
        props_json = self.data['everything']['annotations'][0]['properties']
        props_obj = AnnotationProperties(props_json)
        self.assertEqual(props_json, json.loads(props_obj.serialize()))
        self.assertEqual(props_json['id'], props_obj.id)
        self.assertEqual(props_json['start'], props_obj.get('start'))
        self.assertEqual(props_json['end'], props_obj.get('end'))
        # normal deletion
        props_obj['new_prop'] = 'new_prop_value'
        del props_obj['new_prop']
        self.assertNotIn('new_prop', props_obj)
        
        # deletion of a required property
        with self.assertRaises(AttributeError):
            del props_obj['id']
        
        # deletion of a non-existing property
        with self.assertRaises(KeyError):
            del props_obj['notfound']

    def test_empty_annotation_property(self):
        a = Annotation({
            '@type': ThingType.Thing,
            'properties': {
                'id': 'a1',
                'empty_str_prop': "",
                'nonempty_str_prop': "string",
                'empty_lst_prop': []
            }
        })
        self.assertEqual(a['empty_str_prop'], "")
        self.assertEqual(a['empty_lst_prop'], [])
        self.assertEqual(4, len(a.properties.keys()))
        a_serialized = a.serialize()
        json.loads(a_serialized)
        self.assertEqual(json.loads(a_serialized)['properties']['empty_str_prop'], "")
        self.assertEqual(json.loads(a_serialized)['properties']['empty_lst_prop'], [])
        a_roundtrip = Annotation(a_serialized)
        self.assertEqual(a_roundtrip.get_property('empty_str_prop'), "")
        self.assertEqual(a_roundtrip.get_property('empty_lst_prop'), [])
        self.assertEqual(4, len(a.properties.keys()))

    def test_annotation_view_level_defaults(self):
        # `document` is set in the view's `contains`, not on the annotation;
        # it resolves through the parent view at read time
        mmif = self.data['everything']['mmif']
        first_view_first_ann = mmif['v1']['v1:s1']
        self.assertFalse('document' in first_view_first_ann.properties.keys())
        self.assertFalse('document' in first_view_first_ann._props_ephemeral.keys())
        self.assertTrue('document' in first_view_first_ann)
        self.assertEqual('m1', first_view_first_ann.get_property('document'))

    def test_annotation_ephemeral_start_end_props(self):
        mmif_obj = Mmif(validate=False)
        view = mmif_obj.new_view()
        # Create target annotations (e.g., TimePoint)
        tp1 = view.new_annotation(AnnotationTypes.TimePoint, timePoint=0)
        tp2 = view.new_annotation(AnnotationTypes.TimePoint, timePoint=10)
        # Create an annotation with targets, but no start/end
        tf = view.new_annotation(AnnotationTypes.TimeFrame, targets=[tp1.id, tp2.id])
        # After deserialization, ephemeral start/end should be set
        mmif_roundtrip = Mmif(mmif_obj.serialize(), validate=False)
        tf_roundtrip = mmif_roundtrip[view.id][tf.id]
        assert 'start' in tf_roundtrip._props_ephemeral
        assert 'end' in tf_roundtrip._props_ephemeral
        assert tf_roundtrip._props_ephemeral['start'] == 0
        assert tf_roundtrip._props_ephemeral['end'] == 10
        
    def test_property_types(self):
        ann = Annotation()
        ann.id = 'a1'
        for a_type, a_value in zip([str, int, float, bool, type(None)], ['str', '1', '1.1', False, None]):
            ann.add_property(a_type.__name__, a_value)
            ann.add_property(a_type.__name__ + '_list', [a_value])
        ann.add_property("list_list", [[1], [2]])
        ann.add_property("dict", {"k1": "v1"})
        ann.add_property("dict_list", {"k1": ["v1"]})

    def test_get_property(self):
        v = View()
        a = v.new_annotation(AnnotationTypes.Annotation)
        a.add_property('prop1', 'value1')
        self.assertEqual(a.properties['prop1'], 'value1')
        self.assertEqual(a['properties']['prop1'], 'value1')
        self.assertEqual(a.get_property('prop1'), 'value1')
        self.assertEqual(a['prop1'], 'value1')
        self.assertEqual(a.id, a['id'])
        self.assertEqual(a.id, a.get_property('id'))
    
    def test_get_property_with_alias(self):
        v = View()
        tf1 = v.new_annotation(AnnotationTypes.TimeFrame, start=0, end=10, label="speech")
        self.assertEqual(tf1.get_property('label'), "speech")
        self.assertEqual(tf1.get_property('frameType'), "speech")
        # for every alias group the vocabulary defines on these types: a
        # deprecated spelling is stored under the canonical name (with a
        # deprecation warning), and either spelling reads, tests membership,
        # and deletes against that single key
        for at_type in (AnnotationTypes.TimeFrame, AnnotationTypes.BoundingBox, AnnotationTypes.Token):
            for canonical, group in at_type._property_aliases.items():
                for alias in group - {canonical}:
                    with warnings.catch_warnings(record=True) as caught_warnings:
                        warnings.simplefilter("always")
                        ann = v.new_annotation(at_type, **{alias: "x"})
                    self.assertEqual(1, len([w for w in caught_warnings
                                             if issubclass(w.category, DeprecationWarning)]))
                    self.assertEqual([canonical], [k for k in ann.properties if k in (canonical, alias)])
                    self.assertIn(alias, ann.properties)
                    self.assertEqual("x", ann.properties[alias])
                    self.assertEqual("x", ann.get_property(canonical))
                    self.assertEqual("x", ann.get_property(alias))
                    del ann.properties[alias]
                    self.assertNotIn(canonical, ann.properties)
        # setting one property twice under different spellings: the last
        # write wins, as for any property; frameLabel is not an alias
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            tf3 = v.new_annotation(AnnotationTypes.TimeFrame, start=10, end=20,
                                   label="speech", frameType="nonspeech", frameLabel="speech")
        self.assertEqual("nonspeech", tf3.get_property('label'))
        self.assertEqual("speech", tf3.get_property('frameLabel'))

    def test_alias_precedes_view_contains_default(self):
        # An annotation-level value always wins over a view-level `contains`
        # default for the same canonical property, and its alias name must
        # resolve to that same annotation-level value, never to the
        # `contains` default, regardless of whether the annotation supplied
        # its value under the canonical name or one of its aliases. When
        # there is no annotation-level value at all, a genuine view-level
        # default applies and is queryable through both names.
        tf = "http://mmif.clams.ai/vocabulary/TimeFrame/v6"

        def get_property_resolution(ann_props, contains_props):
            raw = {
                "metadata": {"mmif": "http://mmif.clams.ai/1.2.0"},
                "documents": [{"@type": "http://mmif.clams.ai/vocabulary/VideoDocument/v1",
                               "properties": {"id": "m1", "mime": "video/mp4",
                                              "location": "file:///v.mp4"}}],
                "views": [{"id": "v1",
                           "metadata": {"app": "http://x/1", "contains": {tf: contains_props}},
                           "annotations": [{"@type": tf,
                                            "properties": {"id": "v1:a1", "start": 0,
                                                           "end": 5, **ann_props}}]}]
            }
            return Mmif(json.dumps(raw), validate=False)['v1:a1']

        # own value set via the deprecated alias (frameType); contains gives a
        # default under the canonical name (label). The alias-set value wins.
        ann = get_property_resolution({"frameType": "bars"}, {"label": "X"})
        self.assertEqual('bars', ann.get_property('label'))
        self.assertEqual('bars', ann.get_property('frameType'))

        # own value set via the canonical name (label) itself; contains gives
        # a default for that same canonical name. The annotation's own value
        # still wins, and the alias (frameType) must resolve to it too, not
        # to the contains default.
        ann = get_property_resolution({"label": "bars"}, {"label": "credits"})
        self.assertEqual('bars', ann.get_property('label'))
        self.assertEqual('bars', ann.get_property('frameType'))

        # no own value at all: the view-level default applies, and is
        # queryable through both the canonical name and its alias.
        ann = get_property_resolution({}, {"label": "bars"})
        self.assertEqual('bars', ann.get_property('label'))
        self.assertEqual('bars', ann.get_property('frameType'))

        # the view-level default may itself use the deprecated spelling
        ann = get_property_resolution({}, {"frameType": "bars"})
        self.assertEqual('bars', ann.get_property('label'))
        self.assertEqual('bars', ann.get_property('frameType'))
        ann = get_property_resolution({"label": "own"}, {"frameType": "X"})
        self.assertEqual('own', ann.get_property('label'))
        self.assertEqual('own', ann.get_property('frameType'))

        # both spellings on the annotation itself: the canonical one wins,
        # with a warning, and only the canonical key remains
        with self.assertWarns(UserWarning):
            ann = get_property_resolution({"frameType": "B", "label": "A"}, {})
        self.assertEqual('A', ann.get_property('label'))
        self.assertEqual('A', ann.get_property('frameType'))
        self.assertNotIn('frameType', list(ann.properties))

    def test_change_id(self):
        anno_obj: Annotation = self.data['everything']['mmif']['v5:bb1']

        anno_obj.id = 'v5:bb200'
        self.assertEqual('v5:bb200', anno_obj.id)
        self.assertEqual('v5:bb200', anno_obj._short_id)

        serialized = json.loads(anno_obj.serialize())
        new_id = serialized['properties']['id']
        self.assertEqual('v5:bb200', new_id)

        serialized_mmif = json.loads(self.data['everything']['mmif'].serialize())
        new_id_from_mmif = serialized_mmif['views'][4]['annotations'][0]['properties']['id']
        self.assertEqual('v5:bb200', new_id_from_mmif)


class TestDocument(unittest.TestCase):

    def setUp(self) -> None:
        self.data = {i: {'string': example,
                         'json': json.loads(example),
                         'mmif': Mmif(example),
                         'documents': json.loads(example)['documents']}
                     for i, example in MMIF_EXAMPLES.items()}
    
    def test_text_document(self):
        t = tempfile.NamedTemporaryFile(delete=False)
        new_text = 'new document is added'
        t.write(bytes(new_text, 'utf8'))
        t.close()
        v = View()
        td1 = v.new_textdocument(new_text)
        self.assertEqual(new_text, td1.text_value)
        td2 = v.new_textdocument('')
        # must return None when no location is set
        self.assertIsNone(td2.location)
        self.assertIsNone(td2.location_scheme())
        self.assertIsNone(td2.location_path())
        self.assertIsNone(td2.location_address())
        td2.location = t.name
        self.assertEqual(new_text, td2.text_value)
        
    def test_get_property(self):
        d = Document()
        d.at_type = DocumentTypes.TextDocument
        d.id = 'd1'
        d.location = 'file:///some/file.txt'
        d.add_property('prop1', 'value1')
        self.assertEqual(d.id, d.get_property('id'))
        self.assertEqual(d.location, d.get_property('location'))
        self.assertEqual('value1', d.get_property('prop1'))
        # document types have no property aliases; a name that is an alias
        # for annotation types (word) is stored as spelled, without a warning
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            d.properties['word'] = 'w'
        self.assertIn('word', list(d.properties))
        self.assertEqual('w', d.get_property('word'))
        d.id = 'v1:d1'
        self.assertEqual('v1:d1', d.long_id)
        self.assertEqual('v1:d1', d._short_id)
        self.assertEqual('v1', d.parent)

    def test_nontext_document(self):
        ad = Document()
        ad.at_type = DocumentTypes.AudioDocument
        with self.assertRaises(ValueError):
            assert ad.text_language is None
        with self.assertRaises(ValueError):
            assert ad.text_value is None
        with self.assertRaises(ValueError):
            ad.text_value = 'non-text document must not have ``@text`` field'
        with self.assertRaises(ValueError):
            ad.text_value = 'tlh'

    def test_init(self):
        for i, datum in self.data.items():
            for j, document in enumerate(datum['documents']):
                try:
                    _ = Document(document)
                except Exception as ex:
                    self.fail(f"{type(ex)}: {str(ex)}: {i} {document['id']}")

    def test_document_properties(self):
        props_json = self.data['everything']['documents'][0]['properties']
        props_obj = DocumentProperties(props_json)
        self.assertEqual(props_json, json.loads(props_obj.serialize()))
    
    def test_document_added_properties(self):
        mmif = Mmif(self.data['everything']['string'])
        doc1 = Document()
        doc1.at_type = DocumentTypes.TextDocument
        doc1.id = 'doc1'
        doc1.location = 'aScheme:///data/doc1.txt'
        # `mime` is a special prop and shouldn't be added to "temporary" props
        doc1.add_property('mime', 'text')
        doc1_roundtrip = Document(doc1.serialize())
        self.assertEqual('text', doc1_roundtrip.get('mime'))
        # but a generic prop should be added to "temporary" props
        # ("temporary" props dict will be lost after `Document`-level serialization)
        doc1.add_property('author', 'me')
        doc1_roundtrip = Document(doc1.serialize())
        self.assertNotIn('author', doc1_roundtrip.properties)
        # then converted to an `Annotation` annotation during serialization at `Mmif`-level
        mmif.add_document(doc1)
        ## no Annotation before serialization
        self.assertEqual(0, len(list(mmif.views.get_last_contentful_view().get_annotations(AnnotationTypes.Annotation, author='me'))))
        ## after serialization, the `Annotation` annotation should be added to the last view
        ## note that we didn't add any views, so the last view before and after the serialization are the same
        mmif_roundtrip = Mmif(mmif.serialize())
        self.assertTrue(next(mmif_roundtrip.views.get_last_contentful_view().get_annotations(AnnotationTypes.Annotation, author='me')))
        # finally, when deserialized back to a Mmif instance, the `Annotation` props should be added
        # as a property of the document 
        doc1_mmif_roundtrip = mmif_roundtrip['doc1']
        self.assertEqual(0, len(doc1_mmif_roundtrip._props_pending))
        self.assertEqual('me', doc1_mmif_roundtrip.get_property('author'))

    def _new_document(self, **properties):
        doc = Document()
        doc.at_type = DocumentTypes.TextDocument
        doc.id = 'doc1'
        for name, value in properties.items():
            doc.add_property(name, value)
        return doc

    def test_location_and_mime_are_set_once(self):
        doc = self._new_document(location='file:///data/doc1.txt', mime='text/plain')
        for name, value in (('location', 'file:///data/other.txt'), ('mime', 'video/mp4')):
            with self.assertRaisesRegex(AttributeError, 'read-only'):
                doc.add_property(name, value)
        self.assertEqual('file:///data/doc1.txt', doc.location)
        self.assertEqual('text/plain', doc.properties.mime)

    def test_set_once_allows_same_value(self):
        doc = self._new_document(location='/data/doc1.txt', mime='text/plain')
        doc.add_property('location', '/data/doc1.txt')
        doc.add_property('mime', 'text/plain')
        inline = self._new_document(text={'@value': 'hello'})
        inline.add_property('text', {'@value': 'hello'})
        self.assertEqual('hello', inline.text_value)

    def test_text_is_set_once(self):
        for name in ('text', '@text', '_text'):
            doc = self._new_document(text={'@value': 'hello'})
            with self.assertRaisesRegex(AttributeError, 'read-only'):
                doc.add_property(name, {'@value': 'changed'})
            self.assertEqual('hello', doc.text_value)

    def test_text_is_refused_with_location(self):
        doc = self._new_document(location='file:///data/doc1.txt')
        with self.assertRaisesRegex(AttributeError, 'read-only'):
            doc.add_property('text', {'@value': 'hello'})

    def test_text_can_be_built_in_steps_until_it_has_a_value(self):
        # `app-paddleocr-wrapper` sets `@language` and `@value` in two calls
        doc = self._new_document()
        doc.add_property('text', {'@language': 'en'})
        doc.add_property('text', {'@value': 'hello'})
        self.assertEqual('hello', doc.text_value)

    def test_add_property_on_existing_key_goes_to_pending(self):
        raw = {'@type': str(DocumentTypes.TextDocument),
               'properties': {'id': 'd1', 'location': 'file:///a.txt', 'author': 'me'}}
        in_memory = self._new_document(location='file:///a.txt')
        in_memory.properties['author'] = 'me'
        for doc in (Document(raw), in_memory):
            doc.add_property('author', 'you')
            self.assertEqual('you', doc._props_pending['author'])
            self.assertEqual('me', doc.properties['author'])
            self.assertEqual('you', doc.get_property('author'))

    def test_document_pending_property_membership(self):
        # regression for issue #390: a property added via `add_property`
        # lands in `_props_pending` and must be visible through `get_property`,
        # subscripting, AND the `in` operator consistently -- without needing a
        # serialize/deserialize round trip first.
        doc = Document()
        doc.at_type = DocumentTypes.VideoDocument
        doc.id = 'doc1'
        doc.add_property('fps', 29.97)
        self.assertIn('fps', doc._props_pending)
        # all three access paths must agree
        self.assertEqual(29.97, doc.get_property('fps'))
        self.assertEqual(29.97, doc['fps'])
        self.assertIn('fps', doc)
        # special fields and absent keys are unaffected
        self.assertIn('id', doc)
        self.assertEqual('doc1', doc['id'])
        self.assertNotIn('nope', doc)
        with self.assertRaises(KeyError):
            _ = doc['nope']
        # an unset `location` must read as absent, not as always-present None
        self.assertNotIn('location', doc)
        with self.assertRaises(KeyError):
            _ = doc['location']
        self.assertIsNone(doc.get('location'))
        doc.location = 'file:///tmp/doc1.mp4'
        self.assertIn('location', doc)
        self.assertEqual('file:///tmp/doc1.mp4', doc['location'])

    def test_document_adding_duplicate_properties(self):
        mmif = Mmif(self.data['everything']['string'])
        doc1 = Document()
        mmif.add_document(doc1)
        did = 'doc1'
        # last view before serialization rounds
        r0_vid = mmif.views.get_last_contentful_view().id
        doc1.at_type = DocumentTypes.TextDocument
        doc1.id = did
        doc1.location = 'aScheme:///data/doc1.txt'
        doc1.add_property('author', 'me')
        doc1.add_property('publisher', 'they')
        
        # sanity checks
        self.assertEqual(2, len(doc1._props_pending))
        self.assertEqual('me', doc1.get_property('author'))
        
        # new value should overwrite the existing before being serialized
        doc1.add_property('author', 'you')
        self.assertEqual(2, len(doc1._props_pending))
        self.assertEqual('you', doc1.get_property('author'))
        
        # first round of serialization
        mmif_roundtrip1 = Mmif(mmif.serialize())  # as we didn't add any views, two `Annotation` annotations should be in the last view of the original MMIF
        doc1 = mmif_roundtrip1[did]
        # adding duplicate value should not be serialized into a new Annotation object
        ## new view to 
        v = mmif_roundtrip1.new_view()
        r1_vid = v.id
        v.metadata.app = tester_appname
        doc1.add_property('author', 'you')  # duplicate value
        doc1.add_property('publisher', 'they')  # duplicate value
        ## stored in temporary props even when the value is the same
        self.assertEqual(2, len(doc1._props_pending))
        mmif_roundtrip2 = Mmif(mmif_roundtrip1.serialize())
        ## but not serialized
        self.assertEqual(0, len(list(mmif_roundtrip2[r1_vid].get_annotations(AnnotationTypes.Annotation))))

        # adding non-duplicate value should be serialized into a new Annotation object
        # even when there is a duplicate key in a previous view
        doc1 = mmif_roundtrip2[did]
        v = mmif_roundtrip2.new_view()
        r2_vid = v.id
        v.metadata.app = tester_appname
        v.new_annotation(AnnotationTypes.Region, document=did)
        doc1.add_property('author', 'me')
        doc1.add_property('publisher', 'they')
        self.assertEqual(2, len(doc1._props_pending))
        mmif_roundtrip3 = Mmif(mmif_roundtrip2.serialize())
        r0_v_anns = list(mmif_roundtrip3[r0_vid].get_annotations(AnnotationTypes.Annotation))
        r1_v_anns = list(mmif_roundtrip3[r1_vid].get_annotations(AnnotationTypes.Annotation))
        r2_v_anns = list(mmif_roundtrip3[r2_vid].get_annotations(AnnotationTypes.Annotation))
        # two props (`author` and `publisher`) are serialized to one `Annotation` objects
        self.assertEqual(1, len(r0_v_anns))  
        self.assertEqual(0, len(r1_v_anns))
        self.assertEqual(1, len(r2_v_anns))
        
        # when the value is different, two same-key props co-exist in two Annotation objects
        self.assertEqual('you', r0_v_anns[0].get_property('author'))
        self.assertEqual('me', r2_v_anns[0].get_property('author'))

        # but the Annotation object should not be created when the value is the same
        self.assertTrue('publisher' in r0_v_anns[0])
        self.assertFalse('publisher' in r2_v_anns[0])

    def test_document_added_properties_with_manual_capital_annotation(self):
        mmif = Mmif(validate=False)
        v = mmif.new_view()
        did = 'doc1'
        v.metadata.app = tester_appname
        v.metadata.new_contain(AnnotationTypes.Annotation, document=did)
        doc1 = Document()
        mmif.add_document(doc1)
        doc1.at_type = DocumentTypes.TextDocument
        doc1.id = did
        doc1.location = 'aScheme:///data/doc1.txt'

        # test auto-generation disabled when an Annotation instance is added manually during current app's run
        v.new_annotation(AnnotationTypes.Annotation, author='me', publisher='they')
        doc1.add_property('author', 'me')
        mmif_roundtrip = Mmif(mmif.serialize())
        ## should be only one Annotation object, from manual call of `new_annotation`
        self.assertEqual(1, len(list(mmif_roundtrip.views.get_last_contentful_view().get_annotations(AnnotationTypes.Annotation))))

    def test_view_id_counts_rebuilt_on_deserialize(self):
        # regression for issue #393: `_id_counts` is not serialized, so after
        # deserialization the next generated id must not collide with an existing
        # one already present in the view.
        mmif = Mmif(validate=False)
        doc = Document(); doc.at_type = DocumentTypes.VideoDocument
        doc.id = 'd1'; doc.location = 'file:///v.mp4'
        mmif.add_document(doc)
        v = mmif.new_view()
        v.metadata.app = tester_appname
        a1 = v.new_annotation(AnnotationTypes.Annotation, document='d1', frameCount=10)
        self.assertTrue(a1.id.endswith('an_1'))
        # round-trip: the reloaded view still contains `an_1` but starts with an
        # empty counter unless rebuilt
        v2 = Mmif(mmif.serialize())[v.id]
        a2 = v2.new_annotation(AnnotationTypes.Annotation, document='d1', duration=20)
        self.assertTrue(a2.id.endswith('an_2'))   # must not regenerate an_1

    def test_capital_annotation_no_collision_across_apps(self):
        # regression for issue #393: a downstream app re-deriving a document
        # property with a *different* value must not crash on serialize; the
        # distinct value is recorded as an additional capital annotation
        # (value-based de-dup preserves both assertions), not a colliding one.
        m = Mmif(validate=False)
        d = Document()
        d.at_type = DocumentTypes.VideoDocument
        d.id = 'd1'
        d.location = 'file:///v.mp4'
        m.add_document(d)
        v1 = m.new_view(); v1.metadata.app = 'http://app/producer'
        v1.new_annotation(AnnotationTypes.TimeFrame, label='bars')
        d.add_property('frameCount', 51248.0)
        d.add_property('duration', 1709977.0)

        # downstream app loads it and re-derives a *different* duration value
        m2 = Mmif(m.serialize())
        d2 = m2['d1']
        v2 = m2.new_view(); v2.metadata.app = 'http://app/consumer'
        v2.new_annotation(AnnotationTypes.TimeFrame, label='caption')
        d2.add_property('frameCount', 51248)      # same value -> de-duped away
        d2.add_property('duration', 1709975)      # different value -> new annotation
        out = Mmif(m2.serialize())                # must not raise KeyError

        caps = [a for view in out.views
                for a in view.get_annotations(AnnotationTypes.Annotation)]
        durations = {a.get_property('duration') for a in caps if 'duration' in a}
        # both distinct duration assertions coexist; neither is lost or overwritten
        self.assertEqual(2, len(caps))
        self.assertEqual({1709977.0, 1709975}, durations)

    def test_factor_out_shared_properties(self):
        # A view-level metadata property (document/timeUnit/label) shared
        # across all annotations of a type is factored up into the view's
        # `contains` on serialize, while an instance-level property that
        # differs (note) stays on the annotations. The shared `label` is
        # spelled by its alias (frameType) on one annotation, so this also
        # covers factoring across spellings and round-tripping a factored-out
        # value through its alias, not just its canonical name.
        m = Mmif(validate=False)
        v = m.new_view(); v.metadata.app = tester_appname
        v.new_annotation(AnnotationTypes.TimeFrame, document='m1', timeUnit='ms',
                         start=0, end=5, label='bars', note='first')
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            v.new_annotation(AnnotationTypes.TimeFrame, document='m1', timeUnit='ms',
                             start=5, end=9, frameType='bars', note='second')
        out = json.loads(m.serialize())
        vout = out['views'][0]
        tf_key = next(k for k in vout['metadata']['contains'] if 'TimeFrame' in k)
        contains = vout['metadata']['contains'][tf_key]
        # shared `document`/`timeUnit`/`label` are factored up ...
        self.assertEqual('m1', contains.get('document'))
        self.assertEqual('ms', contains.get('timeUnit'))
        self.assertEqual('bars', contains.get('label'))
        for a in vout['annotations']:
            # ... and removed from each annotation ...
            self.assertNotIn('document', a['properties'])
            self.assertNotIn('timeUnit', a['properties'])
            self.assertNotIn('label', a['properties'])
            # ... while anchors and the differing `note` stay per-annotation
            self.assertIn('start', a['properties'])
            self.assertIn('note', a['properties'])
        # round-trip: the factored values still resolve per annotation,
        # including through the `label` alias (`frameType`)
        m2 = Mmif(m.serialize())
        for a in m2.views[0].get_annotations(AnnotationTypes.TimeFrame):
            self.assertEqual('m1', a.get_property('document'))
            self.assertEqual('ms', a.get_property('timeUnit'))
            self.assertEqual('bars', a.get_property('label'))
            self.assertEqual('bars', a.get_property('frameType'))

    def test_factor_out_protects_listed_props_and_skips_singletons(self):
        # Blocklisted props (anchors/links) are never factored even when
        # identical across annotations; a type with a single annotation is
        # skipped (needs > 1 to be genuinely shared).
        m = Mmif(validate=False)
        v = m.new_view(); v.metadata.app = tester_appname
        tf = v.new_annotation(AnnotationTypes.TimeFrame, start=0, end=5)
        td1 = v.new_textdocument(text='a'); td2 = v.new_textdocument(text='b')
        # two Alignments share the same `source` -- must NOT be factored out
        v.new_annotation(AnnotationTypes.Alignment, source=tf.id, target=td1.id)
        v.new_annotation(AnnotationTypes.Alignment, source=tf.id, target=td2.id)
        out = json.loads(m.serialize())
        aligns = [a for a in out['views'][0]['annotations'] if 'Alignment' in a['@type']]
        for a in aligns:
            self.assertIn('source', a['properties'])
        # a single-annotation type is not factored (threshold)
        m2 = Mmif(validate=False); v2 = m2.new_view(); v2.metadata.app = tester_appname
        v2.new_annotation(AnnotationTypes.TimeFrame, document='m1', start=0, end=5)
        out2 = json.loads(m2.serialize())
        self.assertIn('document', out2['views'][0]['annotations'][0]['properties'])

    def test_alignment_cached_from_view_level_source_target(self):
        # regression for the `_cache_alignment` fix: `source`/`target` supplied
        # as view-level `contains` defaults (distributed to ephemeral, absent
        # from the annotation's own properties) must still be honored.
        al = "http://mmif.clams.ai/vocabulary/Alignment/v1"
        tf = "http://mmif.clams.ai/vocabulary/TimeFrame/v6"
        td = "http://mmif.clams.ai/vocabulary/TextDocument/v2"
        raw = {
            "metadata": {"mmif": "http://mmif.clams.ai/1.2.0"},
            "documents": [],
            "views": [{"id": "v1",
                       "metadata": {"app": "http://x/1", "contains": {
                           al: {"source": "v1:tf1", "target": "v1:td1"}}},
                       "annotations": [
                           {"@type": tf, "properties": {"id": "v1:tf1", "start": 0, "end": 5}},
                           {"@type": td, "properties": {"id": "v1:td1", "text": {"@value": "x"}}},
                           {"@type": al, "properties": {"id": "v1:a1"}}]}]
        }
        m = Mmif(json.dumps(raw), validate=False)
        self.assertTrue(list(m['v1:tf1'].get_all_aligned()))

    @pytest.mark.filterwarnings('ignore::DeprecationWarning')
    def test_factor_out_shared_properties_flag(self):
        # `factor_out_shared_properties` gates factoring independently of
        # `autogenerate_capital_annotations`.
        m = Mmif(validate=False)
        v = m.new_view(); v.metadata.app = tester_appname
        v.new_annotation(AnnotationTypes.TimeFrame, document='m1', start=0, end=5)
        v.new_annotation(AnnotationTypes.TimeFrame, document='m1', start=5, end=9)
        # disabled -> shared `document` stays on each annotation
        off = json.loads(m.serialize(factor_out_shared_properties=False))
        for a in off['views'][0]['annotations']:
            self.assertIn('document', a['properties'])
        # independent of generation: a reloaded MMIF (props already in
        # `.properties`) is still factored with capital-annotation generation OFF
        reloaded = Mmif(m.serialize(factor_out_shared_properties=False))
        on = json.loads(reloaded.serialize(autogenerate_capital_annotations=False,
                                           factor_out_shared_properties=True))
        tf_key = next(k for k in on['views'][0]['metadata']['contains'] if 'TimeFrame' in k)
        self.assertEqual('m1', on['views'][0]['metadata']['contains'][tf_key].get('document'))
        for a in on['views'][0]['annotations']:
            self.assertNotIn('document', a['properties'])

    def test_capital_annotation_generation_viewfinder(self):
        mmif = Mmif(validate=False)
        for i in range(1, 3):
            doc = Document()
            doc.at_type = DocumentTypes.TextDocument
            doc.id = f'doc{i}'
            doc.location = f'aScheme:///data/doc{i}.txt'
            mmif.add_document(doc)

            v = mmif.new_view()
            v.id = f'v{i}'
            v.metadata.app = tester_appname
            v.new_annotation(AnnotationTypes.Region, document=doc.id)
            mmif.add_view(v)
        authors = ['me', 'you']
        for i in range(2):
            mmif[f'doc{i+1}'].add_property('author', authors[i])
        mmif_roundtrip = Mmif(mmif.serialize())
        for i in range(1, 3):
            cap_anns = list(mmif_roundtrip[f'v{i}'].get_annotations(AnnotationTypes.Annotation))
            self.assertEqual(1, len(cap_anns))
            self.assertEqual(authors[i-1], cap_anns[0].get_property('author'))
            
    def _mmif_with_writable_document(self):
        """
        A document created by the current app in its own view, with a
        property added afterwards.
        """
        mmif = Mmif(validate=False)
        v = mmif.new_view()
        v.metadata.app = tester_appname
        td = v.new_textdocument(text='new text')
        td.add_property('author', 'me')
        return mmif, v, td

    def test_capital_annotation_in_place_for_writable_documents(self):
        # the property goes into the document itself, not into a separate
        # Annotation, both in the serialized output and through the live
        # method
        mmif, v, td = self._mmif_with_writable_document()
        roundtrip = Mmif(mmif.serialize())
        self.assertEqual('me', roundtrip[td.id].properties['author'])
        self.assertEqual(0, len(list(roundtrip[v.id].get_annotations(AnnotationTypes.Annotation))))
        self.assertNotIn(AnnotationTypes.Annotation, roundtrip[v.id].metadata.contains)
        mmif, v, td = self._mmif_with_writable_document()
        mmif.generate_capital_annotations()
        self.assertEqual('me', td.properties['author'])
        self.assertEqual(0, len(list(v.get_annotations(AnnotationTypes.Annotation))))

    def test_deserialize_with_whole_mmif(self):
        for i, datum in self.data.items():
            for j, document in enumerate(datum['documents']):
                try:
                    document_obj = datum['mmif'][document['properties']['id']]
                except KeyError:
                    self.fail(f"Document {document['properties']['id']} not found in MMIF")
                self.assertIsInstance(document_obj, Document)
                self.assertIsInstance(document_obj.properties, DocumentProperties)

    def test_deserialize_with_medium_str(self):
        for i, datum in self.data.items():
            for j, document in enumerate(datum['documents']):
                document_obj = Document(document)
                self.assertIsInstance(document_obj, Document)
                self.assertIsInstance(document_obj.properties, DocumentProperties)

    def test_serialize_to_medium_str(self):
        for i, datum in self.data.items():
            for j, document in enumerate(datum['documents']):
                document_obj = Document(document)
                serialized = json.loads(document_obj.serialize())
                self.assertEqual(document, serialized, f'Failed on {i}, {document["properties"]["id"]}')

    def test_serialize_with_whole_mmif(self):
        for i, datum in self.data.items():
            for j, document in enumerate(datum['documents']):
                document_serialized = json.loads(datum['mmif'].serialize())['documents'][j]
                self.assertEqual(document, document_serialized, f'Failed on {i}, {document["properties"]["id"]}')


class TestDataStructure(unittest.TestCase):
    def setUp(self) -> None:
        self.mmif_obj = Mmif(MMIF_EXAMPLES['everything'])
        self.datalist = self.mmif_obj.views

    def test_setitem(self):
        self.datalist['v1'] = View({'id': 'v1'})
        self.datalist['v2'] = View({'id': 'v2'})

    def test_append(self):
        self.assertTrue('v256' not in self.datalist._items)
        self.datalist.append(View({'id': 'v256'}))
        self.assertTrue('v256' in self.datalist._items)

    def test_append_overwrite(self):
        try:
            self.datalist.append(View({'id': 'v1'}))
            self.fail('appended without overwrite')
        except KeyError as ke:
            self.assertEqual('Key v1 already exists', ke.args[0])

        try:
            self.datalist.append(View({'id': 'v1'}), overwrite=True)
        except AssertionError:
            raise
        except Exception as ex:
            self.fail(ex.args[0])

    def test_membership(self):
        self.assertIn('v1', self.datalist)

        self.assertNotIn('v200', self.datalist)
        self.datalist['v200'] = View({'id': 'v200'})
        self.assertIn('v200', self.datalist)

    def test_len(self):
        self.assertEqual(8, len(self.datalist))
        for i in range(9, 19):
            self.datalist[f'v{i}'] = View({'id': f'v{i}'})
            self.assertEqual(i, len(self.datalist))

    def test_iter(self):
        for i in range(9, 19):
            self.datalist[f'v{i}'] = View({'id': f'v{i}'})

        for expected_index, (actual_index, item) in zip(range(18), enumerate(self.datalist)):
            self.assertEqual(expected_index, actual_index, "here")
            self.assertEqual(expected_index+1, int(item['id'][1:]))

    def test_setitem_fail_on_reserved_name(self):
        for i, name in enumerate(self.datalist.reserved_names):
            try:
                self.datalist[name] = View({'id': f'v{i+1}'})
                self.fail("was able to setitem on reserved name")
            except KeyError as ke:
                self.assertEqual("can't set item on a reserved name", ke.args[0])

    def test_get(self):
        # Test that get() returns the correct view and returns default for
        # non-existent IDs
        view = self.datalist.get('v1')
        self.assertIsNotNone(view)
        self.assertEqual('v1', view.id)

        # Test default value
        self.assertIsNone(self.datalist.get('nonexistent'))
        self.assertEqual('default', self.datalist.get('nonexistent', 'default'))

    # New tests for pythonic getters (#295)
    def test_integer_indexing(self):
        """Test that DataList supports integer indexing (list-like behavior)."""
        # Positive indexing
        first_view = self.datalist[0]
        self.assertEqual('v1', first_view.id)

        second_view = self.datalist[1]
        self.assertEqual('v2', second_view.id)

        # Negative indexing
        last_view = self.datalist[-1]
        self.assertEqual('v8', last_view.id)

        second_to_last = self.datalist[-2]
        self.assertEqual('v7', second_to_last.id)

    def test_slice_indexing(self):
        """Test that DataList supports slice indexing (list-like behavior)."""
        # Basic slice
        first_three = self.datalist[0:3]
        self.assertEqual(3, len(first_three))
        self.assertIsInstance(first_three, list)
        self.assertEqual('v1', first_three[0].id)
        self.assertEqual('v3', first_three[2].id)

        # Slice with step
        every_other = self.datalist[::2]
        self.assertEqual(4, len(every_other))
        self.assertEqual('v1', every_other[0].id)
        self.assertEqual('v3', every_other[1].id)
        self.assertEqual('v5', every_other[2].id)

        # Slice from middle
        middle = self.datalist[2:5]
        self.assertEqual(3, len(middle))
        self.assertEqual('v3', middle[0].id)
        self.assertEqual('v4', middle[1].id)

        # Empty slice
        empty = self.datalist[10:20]
        self.assertEqual(0, len(empty))

    def test_string_indexing_raises_typeerror(self):
        """Test that DataList raises TypeError for string indexing."""
        # String indexing should raise TypeError
        with self.assertRaises(TypeError) as cm:
            _ = self.datalist['v1']
        self.assertIn("list indices must be integers or slices", str(cm.exception))
        self.assertIn("not str", str(cm.exception))

        # Test with documents list too
        with self.assertRaises(TypeError) as cm:
            _ = self.mmif_obj.documents['m1']
        self.assertIn("list indices must be integers or slices", str(cm.exception))

    def test_get_deprecated_warning(self):
        """Test that get() method raises DeprecationWarning."""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            result = self.datalist.get('v1')

            # Check that warning was raised
            self.assertEqual(1, len(w))
            self.assertTrue(issubclass(w[0].category, DeprecationWarning))
            self.assertIn("deprecated", str(w[0].message).lower())
            self.assertIn("2.0.0", str(w[0].message))

            # But it should still work and return the view
            self.assertIsNotNone(result)
            self.assertEqual('v1', result.id)

    def test_high_level_mmif_string_access(self):
        """Test that high-level Mmif container accepts string IDs."""
        # Mmif should accept string access (container behavior)
        view = self.mmif_obj['v1']
        self.assertEqual('v1', view.id)

        doc = self.mmif_obj['m1']
        self.assertEqual('m1', doc.id)

        # Long-form annotation ID
        ann = self.mmif_obj['v5:bb1']
        self.assertIsNotNone(ann)

    def test_high_level_view_string_access(self):
        """Test that high-level View container accepts string IDs."""
        view = self.mmif_obj['v4']

        # View should accept string access (container behavior)
        ann = view['v4:a1']
        self.assertIsNotNone(ann)
        self.assertEqual('v4:a1', ann.id)

    def test_mmif_get_with_default(self):
        """Test safe access on Mmif with default values."""
        # Existing object
        view = self.mmif_obj.get('v1')
        self.assertIsNotNone(view)
        self.assertEqual('v1', view.id)

        # Non-existent object with default
        result = self.mmif_obj.get('v999', default=None)
        self.assertIsNone(result)

        # Non-existent with custom default
        default_value = "not found"
        result = self.mmif_obj.get('v999', default=default_value)
        self.assertEqual(default_value, result)

    def test_mixed_access_patterns(self):
        """Test that different access patterns can be used together."""
        # Integer access on list
        first_view = self.mmif_obj.views[0]

        # String access on high-level container
        specific_view = self.mmif_obj['v5']

        # All should work
        self.assertEqual('v1', first_view.id)
        self.assertEqual('v5', specific_view.id)

    def test_datalist_all_collections(self):
        """Test that all DataList subclasses behave consistently."""
        # ViewsList
        view_by_int = self.mmif_obj.views[0]
        view_by_container = self.mmif_obj[view_by_int.id]
        self.assertEqual(view_by_int.id, view_by_container.id)

        # DocumentsList
        if len(self.mmif_obj.documents) > 0:
            doc_by_int = self.mmif_obj.documents[0]
            doc_by_container = self.mmif_obj[doc_by_int.id]
            self.assertEqual(doc_by_int.id, doc_by_container.id)

        # AnnotationsList
        view = self.mmif_obj['v4']
        if len(view.annotations) > 0:
            ann_by_int = view.annotations[0]
            ann_by_container = view[ann_by_int.id]
            self.assertEqual(ann_by_int.id, ann_by_container.id)

    def test_update(self):
        other_contains = """{
          "Segment": { "unit": "seconds" },
          "TimePoint": { "unit": "seconds" }
        }"""
        other_datadict = ContainsDict(other_contains)

        other_contains = """{
                  "Segment": { "unit": "seconds" },
                  "TimePoint": { "unit": "milliseconds" , "foo": "bar" }
                }"""
        other_datadict = ContainsDict(other_contains)


@unittest.skipIf(*SKIP_SCHEMA)
class TestSchema(unittest.TestCase):

    schema = json.loads(mmifpkg.get_mmif_json_schema())

    def setUp(self) -> None:
        if DEBUG:
            self.hypos = []

    def tearDown(self) -> None:
        if DEBUG:
            with open('hypotheses.json', 'w') as dump:
                json.dump(self.hypos, dump, indent=2)

    @pytest.mark.slow
    @given(hypothesis_jsonschema.from_schema(schema))
    @settings(max_examples=20, suppress_health_check=list(HealthCheck))
    def test_accepts_valid_schema(self, data):
        if DEBUG:
            self.hypos.append(data)
        try:
            _ = Mmif(json.dumps(data))
        except ValidationError as ve:
            self.fail("didn't accept valid data")


if __name__ == '__main__':
    unittest.main()

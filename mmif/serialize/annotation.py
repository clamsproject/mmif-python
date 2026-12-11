"""
The :mod:`annotation` module contains the classes used to represent a
MMIF annotation as a live Python object.

In MMIF, annotations are created by apps in a workflow as a part
of a view. For documentation on how views are represented, see
:mod:`mmif.serialize.view`.
"""
import functools
import importlib
import itertools
import os
import pathlib
import pkgutil
import re
import typing
import warnings
from collections.abc import Iterator, MutableMapping
from typing import TYPE_CHECKING, Any, TypeVar, cast
from urllib.parse import quote, unquote, urlparse

import mmif_docloc_http

from mmif.vocabulary import DocumentTypesBase, ThingTypesBase

from .. import AnnotationTypes, DocumentTypes
from .model import PRMTV_TYPES, MmifObject

if TYPE_CHECKING:
    from .view import View

__all__ = ['Annotation', 'AnnotationProperties', 'Document', 'DocumentProperties', 'Text', 'canonicalize_prop_name']

T = TypeVar('T')
LIST_PRMTV = list[PRMTV_TYPES]  # list of values (most cases for annotation props)
LIST_LIST_PRMTV = list[LIST_PRMTV]   # list of lists of values (e.g. for coordinates)
DICT_PRMTV = dict[str, PRMTV_TYPES]  # dict of values (`text` prop of `TextDocument` and other complex props)
DICT_LIST_PRMTV = dict[str, LIST_PRMTV]  # dict of list of values (even more complex props)


# some built-in document location helpers
discovered_docloc_plugins = {
    'http': mmif_docloc_http,
    'https': mmif_docloc_http
}
discovered_docloc_plugins.update({
    name[len('mmif_docloc_'):]: importlib.import_module(name) for _, name, _ in pkgutil.iter_modules() if re.match(r'mmif[-_]docloc[-_]', name)
})


@functools.lru_cache(maxsize=None)
def _prop_alias_map(shortname: str) -> dict[str, str]:
    """
    Maps every spelling of an aliased property of a type to the canonical
    name. The table is read from the latest version of the type in the
    vocabulary (``AnnotationTypes.<shortname>``), which is the single source
    of truth for property aliases.

    :param shortname: shortname of the annotation type (e.g. ``TimeFrame``)
    :return: ``{spelling: canonical_name}``, empty for types without aliases
    """
    latest = getattr(AnnotationTypes, shortname, None)
    groups = getattr(latest, '_property_aliases', None) or {}
    return {alias: canonical for canonical, group in groups.items() for alias in group}


def canonicalize_prop_name(at_type: ThingTypesBase, prop_name: str) -> str:
    """
    Resolves a property name to its canonical spelling for the given type.
    Property aliases were introduced in MMIF 1.0.2, when the general
    ``label`` property replaced ``frameType`` (``TimeFrame``) and ``boxType``
    (``BoundingBox``). Names that are not aliases, and types without an alias
    table, are returned unchanged.

    :param at_type: the ``@type`` of the annotation
    :param prop_name: a property name, canonical or deprecated
    :return: the canonical property name
    """
    shortname = getattr(at_type, 'shortname', None)
    if not shortname:
        return prop_name
    return _prop_alias_map(shortname).get(prop_name, prop_name)


class Annotation(MmifObject):
    """
    MmifObject that represents an annotation in a MMIF view.
    """

    def __init__(self, anno_obj: bytes | str | dict | None = None, *_) -> None:
        self._type: ThingTypesBase = ThingTypesBase('')
        # values that are not stored on the annotation itself but cached at
        # load time: properties recorded by capital `Annotation`s (on
        # documents) and computed `start`/`end` (on `targets` annotations)
        self._props_ephemeral: AnnotationProperties = AnnotationProperties(None, self)
        # the view holding this annotation; backs `parent` and the lookup of
        # view-level `contains` defaults
        self._parent_view: 'View | None' = None
        self._alignments: dict = {}  # to hold alignment information (Alignment anno long_id -> aligned anno long_id)
        self.reserved_names.update(('_props_ephemeral', '_parent_view', '_alignments'))
        if not hasattr(self, 'properties'):  # don't overwrite DocumentProperties on super() call
            self.properties: AnnotationProperties = AnnotationProperties(None, self)
            self._attribute_classes = {'properties': AnnotationProperties}
        self.disallow_additional_properties()
        self._required_attributes = ["_type", "properties"]
        super().__init__(anno_obj)
    
    def __hash__(self):
        return hash(self.serialize())
    
    def _deserialize(self, input_dict: dict) -> None:
        self.at_type = input_dict.pop('_type', '')
        # TODO (krim @ 6/1/21): If annotation IDs must follow a certain string format,
        # (e.g. currently auto-generated IDs will always have "prefix"_"number" format)
        # here is the place to parse formatted IDs and store prefixes in the parent mmif object. 
        # (see https://github.com/clamsproject/mmif/issues/64#issuecomment-849241309 for discussion)
        super()._deserialize(input_dict)

    def _cache_alignment(self, alignment_ann: 'Annotation', alignedto_ann: 'Annotation') -> None:
        """
        Cache alignment information. This cache will not be serialized.

        :param alignment_ann: the Alignment annotation that has this annotation on one side
        :param alignedto_ann: the annotation that this annotation is aligned to (other side of Alignment)
        :return: None
        """
        self._alignments[alignment_ann] = alignedto_ann
    
    def aligned_to_by(self, alignment: 'Annotation') -> 'Annotation | None':
        """
        Retrieves the other side of ``Alignment`` annotation that has this annotation on one side. 
        
        :param alignment: ``Alignment`` annotation that has this annotation on one side
        :return: the annotation that this annotation is aligned to (other side of ``Alignment``), 
                 or None if this annotation is not used in the ``Alignment``.
        """
        return self._alignments.get(alignment)
    
    def get_all_aligned(self) -> Iterator['Annotation']:
        """
        Generator to iterate through all alignments and aligned annotations. Note that this generator will yield
        the `Alignment` annotations as well. Every odd-numbered yield will be an `Alignment` annotation, and every
        even-numbered yield will be the aligned annotation. If there's a specific annotation type that you're looking
        for, you need to filter the generated results outside. 
        
        :return: yields the alignment annotation and the aligned annotation.
                 The order is decided by the order of appearance of Alignment annotations in the MMIF
        """
        for alignment, aligned in self._alignments.items():
            yield alignment
            yield aligned
        
        
    def _get_view_default(self, prop_name: str):
        """
        Looks up a view-level default for this annotation's ``@type`` in the
        ``contains`` metadata of the parent view, at read time. Deprecated
        spellings in ``contains`` are matched by their canonical name.

        :param prop_name: a canonical property name
        :return: the default value
        :raises KeyError: if there is no parent view or no such default
        """
        if self._parent_view is not None:
            defaults = self._parent_view.metadata.contains.get(self._type)
            if defaults:
                for name, value in defaults.items():
                    if canonicalize_prop_name(self._type, name) == prop_name:
                        return value
        raise KeyError(prop_name)

    def _resolved_properties(self) -> dict[str, typing.Any]:
        """
        Returns the properties of this annotation as a reader sees them:
        view-level defaults from the parent view's ``contains``, overridden by
        the values stored on the annotation itself. Values cached at load time
        are not included.

        :return: a new dict of canonical property names to values
        """
        resolved: dict = {}
        if self._parent_view is not None:
            defaults = self._parent_view.metadata.contains.get(self._type)
            if defaults:
                for name, value in defaults.items():
                    resolved[canonicalize_prop_name(self._type, name)] = value
        resolved.update(self.properties.items())
        return resolved

    def is_type(self, at_type: str | ThingTypesBase) -> bool:
        """
        Check if the @type of this object matches.
        """
        if isinstance(at_type, str):
            at_type = ThingTypesBase.from_str(at_type)
        return self.at_type == at_type

    @property
    def at_type(self) -> ThingTypesBase:
        return self._type

    @at_type.setter
    def at_type(self, at_type: str | ThingTypesBase) -> None:
        if isinstance(at_type, str):
            self._type = ThingTypesBase.from_str(at_type)
        elif isinstance(at_type, type) and issubclass(at_type, ThingTypesBase):
            # Vocab migration (MMIF spec >= 1.1.1): vocabulary types
            # are now Pydantic classes (not instances). When callers pass the
            # class (e.g., ``AnnotationTypes.TimeFrame``), coerce it to an
            # instance so downstream ``isinstance`` checks still work.
            # Use ``model_construct()`` to skip Pydantic field validation —
            # direct ``__init__`` rejects types with required fields
            # (e.g., ``Alignment`` requires ``source``/``target``).
            vocab_type: Any = at_type
            instance = vocab_type.model_construct()
            instance.initialized_from = vocab_type.uri
            self._type = instance
        else:
            self._type = at_type

    @property
    def parent(self) -> str:
        """
        The ID of the view that holds this annotation. Taken from the view
        itself once the annotation is added to one, otherwise parsed from the
        view-prefixed annotation ID.
        """
        if self._parent_view is not None:
            return self._parent_view.id
        if self.id_delimiter in self.properties.id:
            id_split = self.properties.id.split(self.id_delimiter)
            if len(id_split) == 2:
                return id_split[0]
        raise ValueError(f'Annotation {self.id} does not have a parent view, or its ID does not follow the expected format. ')
    
    @parent.setter
    def parent(self, parent_id: str) -> None:
        """
        .. deprecated:: 1.1.0
           Will be removed in 2.0.0. Use a prefixed annotation ID instead.
          
        Sets the parent view ID of this annotation.
        :param parent_id: 
        """
        warnings.warn('Setting the parent ID is deprecated and will be '
                      'removed in 2.0.0. Use a prefixed annotation ID '
                      'instead.',
                      DeprecationWarning)


    @property
    def id(self) -> str:
        return self.properties.id

    @id.setter
    def id(self, aid: str) -> None:
        self.properties.id = aid
        
    @property
    def long_id(self) -> str:
        """
        .. deprecated:: 1.1.0
           Will be removed in 2.0.0. Use :attr:`id` instead.
        """
        warnings.warn('long_id is deprecated and will be removed in 2.0.0. '
                      'Use id instead.',
                      DeprecationWarning)
        return self.id
    
    @long_id.setter
    def long_id(self, long_id: str) -> None:
        warnings.warn('long_id is deprecated and will be removed in 2.0.0. '
                      'Use id instead.',
                      DeprecationWarning)
        self.id = long_id
    
    @property
    def _short_id(self) -> str:
        # TODO (krim @ 6/27/25): DELETE THIS METHOD!
        """
        Method to directly get "short" form of the ID, not supposed to be used for general purpose, since 
        we want to force usage of "long" form ID when recording and referring annotations. 
        :return: 
        """
        return self.properties.id
    
    @staticmethod
    def check_prop_value_is_simple_enough(
            value: PRMTV_TYPES | LIST_PRMTV | LIST_LIST_PRMTV | DICT_PRMTV | DICT_LIST_PRMTV) -> bool:
        
        def json_primitives(x): 
            return isinstance(x, typing.get_args(PRMTV_TYPES))
        
        def json_primitives_list(x):
            return isinstance(x, list) and all(map(json_primitives, x))
        
        def json_primitives_list_of_list(x):
            return all(map(lambda elem: isinstance(elem, list), x) and map(json_primitives, [subelem for elem in x for subelem in elem]))

        return json_primitives(value) \
            or json_primitives_list(value) \
            or json_primitives_list_of_list(value) \
            or (isinstance(value, dict) and all(map(lambda x: isinstance(x[0], str) and (json_primitives(x[1]) or json_primitives_list(x[1])), value.items())))

    def add_property(self, name: str,
                     value: PRMTV_TYPES | LIST_PRMTV | LIST_LIST_PRMTV | DICT_PRMTV | DICT_LIST_PRMTV) -> None:
        """
        Adds a property to the annotation's properties. A deprecated spelling
        of an aliased property (e.g. ``frameType``) is stored under its
        canonical name (``label``), with a :class:`DeprecationWarning`.

        :param name: the name of the property
        :param value: the property's desired value
        :return: None
        """
        # if self.check_prop_value_is_simple_enough(value):
        self.properties[name] = value
        # else:
        #     raise ValueError("Property values cannot be a complex object. It must be "
        #                      "either string, number, boolean, None, a JSON array of them, "
        #                      "or a JSON object of them keyed by strings."
        #                      f"(\"{name}\": \"{str(value)}\"")

    def __getitem__(self, prop_name: str):
        if prop_name in {'at_type', '@type'}:
            return str(self._type)
        elif prop_name == 'properties':
            return self.properties
        prop_name = canonicalize_prop_name(self._type, prop_name)
        if prop_name in self.properties:
            return self.properties[prop_name]
        elif prop_name in self._props_ephemeral:
            return self._props_ephemeral[prop_name]
        try:
            return self._get_view_default(prop_name)
        except KeyError:
            raise KeyError(f"Property {prop_name} does not exist in this annotation.")

    def get(self, prop_name: str, default=None):
        """
        Safe property access with optional default value.

        Searches for an annotation property by name and returns its value,
        or a default value if not found. This method searches in multiple
        locations with the following priority:

        1. Special fields (``@type``, ``properties``)
        2. Direct properties (in ``annotation.properties``)
        3. Values cached at load time (properties recorded by capital
           ``Annotation`` objects, on documents; computed ``start``/``end``,
           on ``targets`` annotations)
        4. View-level defaults (the parent view's ``contains`` metadata for
           this annotation's ``@type``)

        This allows convenient access to properties without explicitly
        checking the ``properties`` object or view-level metadata. A
        deprecated spelling of an aliased property (e.g. ``frameType``)
        resolves to the canonical property (``label``).

        :param prop_name: The name of the property to retrieve
        :param default: The value to return if the property is not found (default: None)
        :return: The property value, or the default value if not found

        Examples
        --------
        .. code-block:: python

           # Access annotation properties:
           label = annotation.get('label', default='unknown')
           start_time = annotation.get('start', default=0)

           # Access @type:
           at_type = annotation.get('@type')

           # Safe access with custom default:
           targets = annotation.get('targets', default=[])

        See Also
        --------
        __getitem__ : Direct property access that raises KeyError when not found
        get_property : Alias for this method
        """
        try:
            return self.__getitem__(prop_name)
        except KeyError:
            return default

    get_property = get

    def __contains__(self, item):
        try:
            self.__getitem__(item)
            return True
        except KeyError:
            return False
    
    def is_document(self):
        return isinstance(self._type, DocumentTypesBase)


class Document(Annotation):
    """
    Document object that represents a single document in a MMIF file.

    A document is identified by an ID, and contains certain attributes
    and potentially contains the contents of the document itself,
    metadata about how the document was created, and/or a list of
    subdocuments grouped together logically.

    If ``document_obj`` is not provided, an empty Document will be generated.

    :param document_obj: the JSON data that defines the document
    """
    #: the spellings of the ``text`` property in :meth:`add_property`
    _TEXT_PROP_NAMES = frozenset({'text', '@text', '_text'})

    def __init__(self, doc_obj: bytes | str | dict | None = None, *_) -> None:
        # see https://github.com/clamsproject/mmif-python/issues/226 for discussion
        # around the property stores of a document
        # (names changed since, `existing` >> `ephemeral` and `temporary` >> `pending`)
        # properties added to a document that are recorded as capital
        # `Annotation`s. This dict is never cleared. `Mmif.serialize()` writes
        # the records into its output only, so repeated serialization gives
        # the same records. `Mmif.generate_capital_annotations()` writes them
        # into the views, and calling it more than once (e.g., early in
        # clams-python's `ClamsApp.annotate()`) relies on its duplicate check
        # to skip values already written.
        self._props_pending: AnnotationProperties = AnnotationProperties(None, self)
        self.reserved_names.add('_props_pending')
        
        self._type: ThingTypesBase | DocumentTypesBase = ThingTypesBase('')
        self.properties: DocumentProperties = DocumentProperties(None, self)
        self.disallow_additional_properties()
        self._attribute_classes = {'properties': DocumentProperties}
        super().__init__(doc_obj)
    
    def add_property(self, name: str,
                     value: PRMTV_TYPES | LIST_PRMTV | LIST_LIST_PRMTV | DICT_PRMTV | DICT_LIST_PRMTV
                     ) -> None:
        """
        Adds a property to the document's properties.

        ``Document`` objects stay as "read-only" as possible, so a property
        added here is not written to the document. It is kept aside, and
        recorded as a separate ``Annotation`` object when the ``Mmif`` object
        holding the document is serialized (see
        :meth:`mmif.serialize.mmif.Mmif.set_producer`). A document that is not
        in a ``Mmif`` object loses it on serialization. Without a producer,
        recording also needs a view with no error and no warnings.

        A few notes to keep in mind:

        #. ``location``, ``text``, and ``mime`` are set once. A different value
           raises ``AttributeError`` once the document has one, and ``text``
           is also refused on a document with a ``location``. Setting the same
           value again changes nothing. To record a later value of any other
           property, add it here, and it becomes an ``Annotation`` object.
        #. A MMIF can have multiple ``Annotation`` objects with the same
           property name but different values. When this happens, the SDK will
           only keep the latest value (in order of appearances in views list) of
           the property, effectively overwriting the previous values.

        :param name: the name of the property
        :param value: the property's desired value
        """
        # whether this k-v is already recorded can't be told from here, because
        # records live in other views. De-duplication happens when the records
        # are planned, in `Mmif._plan_capital_annotations()` and
        # `ProducerContext._plan_capital_annotations()`
        # TODO: upgrade this set-once check to an ownership-based guardrail:
        # objects the current run created are writable (last write wins,
        # set-once keys excepted); documents that already existed are never
        # changed, and new values become capital `Annotation`s; annotations
        # that already existed refuse `add_property`; "already existed" is
        # defined by the producer context
        if name in self._TEXT_PROP_NAMES:
            text = Text(cast(str | dict, value))
            current = self.properties.text
            if (self.location is not None or current.value) and text != current:
                raise self._read_only_error('text')
            self.properties.text = text
        elif name == "mime":
            mime = str(value)
            if self.properties.mime and self.properties.mime != mime:
                raise self._read_only_error(name)
            self.properties.mime = mime
        elif name == "location":
            location = cast(str, value)
            requested = DocumentProperties()
            requested.location = location
            if self.location is not None and self.location != requested.location:
                raise self._read_only_error(name)
            self.location = location
        elif self.check_prop_value_is_simple_enough(value):
            self._props_pending[name] = value
        else:
            super().add_property(name, value)

    def _read_only_error(self, name: str) -> AttributeError:
        """
        Builds the error for an attempt to change a set-once property.

        :param name: the name of the property
        :return: the error to raise
        """
        return AttributeError(f'Property "{name}" of document {self.id} is '
                              f'read-only. Documents keep the source data '
                              f'they were created with.')

    def __getitem__(self, prop_name: str):
        """
        Property access for ``Document`` objects, following the document
        property hierarchy (highest to lowest priority):

        #. Special fields (``id``, ``location``)
        #. Pending properties (added via :meth:`add_property` after creation,
           to be serialized as capital ``Annotation`` objects)
        #. Stored properties (in ``document.properties``)
        #. Values recorded by existing ``Annotation`` objects
        #. View-level defaults (the parent view's ``contains`` metadata)

        ``Document`` overrides ``__getitem__`` (not only :meth:`get`) so that
        the ``in`` operator, subscripting, and :meth:`get` all agree.
        ``__contains__`` is implemented on top of ``__getitem__``, so without
        this override a property added via :meth:`add_property` (which lands in
        ``_props_pending``) is readable through :meth:`get` yet invisible to
        ``in`` until a serialize/deserialize round trip. See issue #390.

        :param prop_name: the name of the property to retrieve
        :raises KeyError: if the property is not found in any of the stores
        """
        if prop_name == 'id':
            # because all three dicts have `id` key as required field, we need
            # this special case to return the correct value from the correct dict
            return self.id
        elif prop_name == 'location':
            # location is internally stored as `location_`, so the regular
            # lookup below never finds it. Treat an unset location as absent
            # (raise) rather than returning None, so the inherited
            # `__contains__` does not report `'location'` as always present.
            if self.location is None:
                raise KeyError(prop_name)
            return self.location
        elif prop_name in self._props_pending:
            return self._props_pending[prop_name]
        else:
            # Delegates to Annotation.__getitem__(), which checks
            # self.properties, then values recorded by capital `Annotation`s
            # (_props_ephemeral), then the parent view's `contains` defaults.
            # Annotation-level properties take precedence over view-level
            # defaults (MMIF spec >= 1.1.1).
            return super().__getitem__(prop_name)

    def get(self, prop_name, default=None):
        """
        Safe property access with optional default value for Document objects.

        Searches for a document property by name and returns its value, or
        ``default`` if not found, following the priority order documented on
        :meth:`__getitem__`.

        :param prop_name: The name of the property to retrieve
        :param default: The value to return if the property is not found (default: None)
        :return: The property value, or the default value if not found

        Examples
        --------
        .. code-block:: python

           # Access document properties:
           mime = document.get('mime', default='application/octet-stream')
           location = document.get('location')

           # Access properties added after creation (pending):
           author = document.get('author', default='anonymous')
           publisher = document.get('publisher')

           # Access ephemeral properties from Annotation objects:
           sentiment = document.get('sentiment', default='neutral')

        See Also
        --------
        add_property : Add a new property to the document
        mmif.serialize.mmif.Mmif.generate_capital_annotations : How pending properties are serialized
        """
        try:
            return self.__getitem__(prop_name)
        except KeyError:
            return default

    get_property = get
    
    @property
    def text_language(self) -> str:
        if self._type == DocumentTypes.TextDocument:
            return self.properties.text_language
        else:
            raise ValueError("Only TextDocument can have `text` field.")

    @text_language.setter
    def text_language(self, lang_code: str) -> None:
        if self._type == DocumentTypes.TextDocument:
            self.properties.text_language = lang_code
        else:
            raise ValueError("Only TextDocument can have `text` field.")

    @property
    def text_value(self) -> str:
        if self._type == DocumentTypes.TextDocument:
            if self.location:
                f = open(cast(str, self.location_path(nonexist_ok=False)), 'r', encoding='utf8')
                textvalue = f.read()
                f.close()
                return textvalue
            else:
                return self.properties.text_value
        else:
            raise ValueError("Only TextDocument can have `text` field.")

    @text_value.setter
    def text_value(self, text_value: str) -> None:
        if self._type == DocumentTypes.TextDocument:
            self.properties.text_value = text_value
        else:
            raise ValueError("Only TextDocument can have `text` field.")

    @property
    def location(self) -> str | None:
        """
        ``location`` property must be a legitimate URI. That is, should the document be a local file
        then the file:// scheme must be used.
        Returns None when no location is set.
        """
        return self.properties.location

    @location.setter
    def location(self, location: str) -> None:
        self.properties.location = location

    def location_scheme(self) -> str | None:
        """
        Retrieves URI scheme of the document location.
        Returns None when no location is set.
        """
        return self.properties.location_scheme()

    def location_address(self) -> str | None:
        """
        Retrieves the full address from the document location URI.
        Returns None when no location is set.
        """
        return self.properties.location_address()

    def location_path(self, nonexist_ok=True) -> str | None:
        """
        Retrieves a path that's resolved to a pathname in the local file system.
        To obtain the original value of the "path" part in the location string
        (before resolving), use ``properties.location_path_literal`` method.
        Returns None when no location is set.
        
        :param nonexist_ok: if False, raise FileNotFoundError when the resolved path doesn't exist
        """
        return self.properties.location_path_resolved(nonexist_ok=nonexist_ok)


class AnnotationProperties(MmifObject, MutableMapping[str, T]):
    """
    AnnotationProperties object that represents the
    ``properties`` object within a MMIF annotation.

    :param mmif_obj: the JSON data that defines the properties
    """
    _unnamed_attributes: dict

    def __delitem__(self, key: str) -> None:
        key = self._canonical(key)
        frm = None
        for k in self.__iter__():
            if k == key:
                if k in self._required_attributes:
                    raise AttributeError(f'Cannot delete a required attribute "{key}"!')
                elif k in self._unnamed_attributes:
                    frm = self._unnamed_attributes
                    break
                else:
                    frm = self.__dict__
                    break
        if frm is not None:
            del frm[key]
        else:
            raise KeyError(f'Key "{key}" not found.')

    def __iter__(self) -> Iterator[str]:
        """
        ``__iter__`` on Mapping should basically work as ``keys()`` method
        of vanilla dict.
        """
        for key in itertools.chain(self._named_attributes(), self._unnamed_attributes):
            yield key

    def __getitem__(self, key):
        """
        Parent MmifObject class has a __getitem__ method that checks if
        the value is empty when asked for an unnamed attribute. But for
        AnnotationProperties, any arbitrary property that's added
        explicitly by the user (developer) should not be ignored and
        returned even the value is empty.
        """
        key = self._canonical(key)
        if key in self._named_attributes():
            return self.__dict__[key]
        else:
            return self._unnamed_attributes[key]

    def __setitem__(self, key: str, value) -> None:
        """
        Sets a property. A deprecated spelling of an aliased property (e.g.
        ``frameType``) is stored under its canonical name (``label``), with
        a :class:`DeprecationWarning`.
        """
        canonical = self._canonical(key)
        if canonical != key:
            warnings.warn(f'"{key}" is a deprecated alias of "{canonical}", storing the value as "{canonical}".',
                          DeprecationWarning)
        super().__setitem__(canonical, value)

    def __init__(self, mmif_obj: bytes | str | dict | None = None,
                 parent: 'Annotation | None' = None, *_) -> None:
        self.id: str = ''
        # any individual at_type (subclassing this class) can have its own set of required attributes
        self._required_attributes = ["id"]
        # allowing additional attributes for arbitrary annotation properties
        self._unnamed_attributes = {}
        # the Annotation these properties belong to; its `@type` decides which
        # property names are aliases of each other (see `canonicalize_prop_name`)
        self._parent_annotation = parent
        self.reserved_names.add('_parent_annotation')
        super().__init__(mmif_obj)

    def _canonical(self, key: str) -> str:
        if self._parent_annotation is None:
            return key
        return canonicalize_prop_name(self._parent_annotation._type, key)

    def _deserialize(self, input_dict: dict) -> None:
        """
        Deserializes the properties, rewriting deprecated spellings to their
        canonical names so that there is one key per property. When two
        spellings of the same property are present, the canonical one wins
        (or the first one seen, when neither is canonical), with a warning.
        """
        canonical_dict = {}
        # canonical name -> the deprecated spelling it was read from
        from_alias: dict = {}
        for key, value in input_dict.items():
            canonical = self._canonical(key)
            if canonical in canonical_dict and (canonical != key or canonical in from_alias):
                alias = key if canonical != key else from_alias[canonical]
                warnings.warn(f'Both "{alias}" and "{canonical}" are in the properties of '
                              f'"{input_dict.get("id", "")}", but "{alias}" is an alias of "{canonical}". '
                              f'Keeping the value of "{canonical}".', UserWarning)
                if canonical != key:
                    continue
            canonical_dict[canonical] = value
            if canonical != key:
                from_alias[canonical] = key
        super()._deserialize(canonical_dict)


# reserved characters of RFC 3986 and the percent sign; unreserved
# characters are always kept by ``urllib.parse.quote``
_URI_CHARS = ":/?#[]@!$&'()*+,;=%"


class DocumentProperties(AnnotationProperties):
    """
    DocumentProperties object that represents the
    ``properties`` object within a MMIF document.

    :param mmif_obj: the JSON data that defines the properties
    """

    def __init__(self, mmif_obj: bytes | str | dict | None = None,
                 parent: 'Annotation | None' = None, *_) -> None:
        self.mime: str = ''
        # note the trailing underscore here. I wanted to use the name `location`
        # for @property in this class and `Document` class, so had to use a diff
        # name for the variable. See `_serialize()` and `_deserialize()` below
        # to see how this exception is handled
        self.location_: str = ''
        self.text: Text = Text()
        self._attribute_classes = {'text': Text}
        # in theory, either `location` or `text` should appear in a `document`
        # but with current implementation, there's no easy way to set a condition 
        # for `oneOf` requirement
        # see MmifObject::_required_attributes in model.py
        super().__init__(mmif_obj, parent)

    def _deserialize(self, input_dict: dict) -> None:
        if "location" in input_dict:
            self.location = input_dict.pop("location")
        super()._deserialize(input_dict)

    def _serialize(self, *args, **kwargs) -> dict:
        serialized = super()._serialize(**kwargs)
        if "location_" in serialized:
            serialized["location"] = serialized.pop("location_")
        return serialized
    
    @property
    def text_language(self) -> str:
        return self.text.lang

    @text_language.setter
    def text_language(self, lang_code: str) -> None:
        self.text.lang = lang_code

    @property
    def text_value(self) -> str:
        return self.text.value

    @text_value.setter
    def text_value(self, s: str) -> None:
        self.text.value = s

    @property
    def location(self) -> str | None:
        """
        ``location`` property must be a legitimate URI. That is, should the document be a local file 
        then the file:// scheme must be used. 
        When set, a value with no scheme is taken as a local file path
        and converted to a ``file://`` URI, and characters that are not
        allowed in a URI (a space, non-ASCII characters) are
        percent-encoded.
        Returns None when no location is set.
        """
        return self.location_ if len(self.location_) > 0 else None

    @location.setter
    def location(self, location: str) -> None:
        # the stored value is always a valid URI: a value with no scheme
        # is taken as a local file path and converted to a `file://` URI,
        # and in a value with a scheme, characters that are not allowed
        # in a URI (a space, non-ASCII characters) are percent-encoded,
        # while existing percent-escapes are kept as they are
        parsed_location = urlparse(location)
        if parsed_location.scheme is None or len(parsed_location.scheme) == 0:
            self.location_ = pathlib.Path(location).as_uri()
        else:
            self.location_ = quote(location, safe=_URI_CHARS)

    def location_scheme(self) -> str | None:
        """
        Retrieves URI scheme of the document location.
        Returns None when no location is set.
        """
        if self.location is None:
            return None
        return urlparse(self.location).scheme

    def location_address(self) -> str | None:
        """
        Retrieves the full address from the document location URI.
        Returns None when no location is set.
        """
        if self.location is None:
            return None
        parsed_location = urlparse(self.location)
        if len(parsed_location.netloc) == 0:
            return parsed_location.path
        else:
            return "".join((parsed_location.netloc, parsed_location.path))

    def location_path(self) -> str | None:
        """
        .. deprecated:: 1.0.2
           Will be removed in 2.0.0. Use :meth:`location_path_resolved`
           instead.
        """
        warnings.warn('DocumentProperties.location_path() is deprecated and '
                      'will be removed in 2.0.0. Use location_path_resolved()'
                      ' instead.',
                      DeprecationWarning)
        return self.location_path_resolved()
    
    def location_path_resolved(self, nonexist_ok=True) -> str | None:
        """
        Retrieves only path name of the document location (hostname is ignored), 
        and then try to resolve the path name in the local file system.
        The path is percent-decoded.
        This method should be used when the document scheme is ``file`` or empty.
        For other schemes, users should install ``mmif-locdoc-<scheme>`` plugin.
        
        Returns None when no location is set.
        Raise ValueError when no code found to resolve the given location scheme.
        """
        if self.location is None:
            return None
        scheme = self.location_scheme()
        if scheme in ('', 'file'):
            p = unquote(urlparse(self.location).path)
        elif scheme in discovered_docloc_plugins:
            p = discovered_docloc_plugins[scheme].resolve(self.location)
        else:
            raise ValueError(f'Cannot resolve location of scheme "{scheme}". Interested in developing mmif-locdoc-{scheme} plugin? See https://clams.ai/mmif-python/plugins')
        if not nonexist_ok and not os.path.exists(p):
            raise FileNotFoundError(f'Cannot find file "{p}"')
        else:
            return p

    def location_path_literal(self) -> str | None:
        """
        Retrieves only path name of the document location (hostname is ignored). 
        The path is percent-decoded, for any scheme.
        Returns None when no location is set.
        """
        if self.location is None:
            return None
        return unquote(urlparse(self.location).path)


class Text(MmifObject):

    def __init__(self, text_obj: bytes | str | dict | None = None, *_) -> None:
        self._value: str = ''
        self._language: str = ''
        self.disallow_additional_properties()
        self._required_attributes = ["_value"]
        super().__init__(text_obj)

    @property
    def lang(self) -> str:
        return self._language

    @lang.setter
    def lang(self, lang_code: str) -> None:
        # TODO (krim @ 8/11/20): add validation for language code (ISO 639)
        self._language = lang_code

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, s: str) -> None:
        self._value = s

"""Blender authoring tools for standalone OMSI vehicle cabin and path CFGs."""
import base64
import math
import os
import stat
import tempfile
from pathlib import Path

import bpy
import gpu
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from . import omsi_cabin_paths as cfg

KIND = 'omsi_layout_kind'
TAG = 'omsi_layout_record'
FIELD = 'omsi_'
ORDER = 'omsi_layout_order'
SOURCE = 'omsi_layout_source_id'
POINT = 'omsi_layout_point_number'
PACK = 'omsi_layout_pack_number'
SEAT = 'omsi_layout_seat_number'
ROOT = 'layout'
POSITIONS = {'passpos', 'drivpos'}
LINKS = {'pathlink', 'pathlink_oneway'}
REFS = {'entry', 'exit', 'linktonextveh', 'linktoprevveh', 'stamper', 'ticket_sale'}
KINDS = [('cabin', 'Cabin', 'Passenger cabin configuration'), ('paths', 'Paths', 'Passenger walking paths')]
LABELS = {
    'passpos': 'Passenger Position', 'drivpos': 'Driver Position',
    'entry': 'Entry', 'exit': 'Exit', 'linktonextveh': 'Link to Next Vehicle',
    'linktoprevveh': 'Link to Previous Vehicle', 'stamper': 'Ticket Stamper',
    'ticket_sale': 'Ticket Sale', 'ticket_sale_money_point': 'Money Point',
    'ticket_sale_money_point_2': 'Parentable Money Point',
    'ticket_sale_change_point': 'Change Point',
    'ticket_sale_change_point_2': 'Parentable Change Point',
    'pathpnt': 'Path Point', 'pathlink': 'Two-Way Link',
    'pathlink_oneway': 'One-Way Link', 'stepsoundpack': 'Step Sound Pack',
}
FIELD_LABELS = {
    'point': 'Path Point Number', 'height': 'Seat Height (m)',
    'heading': 'Facing (Yaw)', 'var1': 'Variation 1', 'var2': 'Variation 2',
    'step_sound': 'Step Sound Pack (−1: none)', 'room_height': 'Room Height (m)',
    'illumination_explicit': 'Override Interior Lights', 'taken_var': 'Occupancy Variable',
    **{f'light{i}': f'Light {i} (−1: none)' for i in range(1, 5)},
}
_draw_handler = None


def _owner(obj):
    if obj is None or TAG not in obj:
        return None
    owners = [collection for collection in obj.users_collection if KIND in collection]
    return owners[0] if len(owners) == 1 else None


def _outliner_layouts(context):
    if context.screen is None:
        return set()
    layouts = set()
    for area in context.screen.areas:
        if area.type != 'OUTLINER' or area.spaces.active.display_mode != 'VIEW_LAYER':
            continue
        region = next((region for region in area.regions if region.type == 'WINDOW'), None)
        if region is not None:
            with context.temp_override(area=area, region=region):
                layouts.update(item for item in getattr(context, 'selected_ids', ())
                               if isinstance(item, bpy.types.Collection) and KIND in item)
    return layouts


def selected_layout(context):
    """Resolve one selected file; do not silently choose between files."""
    owners = {_owner(obj) for obj in getattr(context, 'selected_objects', ()) if TAG in obj}
    owners.update(_outliner_layouts(context))
    return owners.pop() if len(owners) == 1 else None


def _select(context, obj):
    for selected in context.selected_objects:
        selected.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def _records(collection, tags=None):
    return sorted((obj for obj in collection.objects if ORDER in obj
                   and (tags is None or obj[TAG] in tags)), key=lambda obj: obj[ORDER])


def _path_points(collection):
    return _records(collection, {'pathpnt'})


def is_seated(height):
    return height > 0.01


def passenger_forward(obj):
    direction = obj.matrix_world.to_3x3() @ Vector((0, 1, 0))
    direction.z = 0
    return direction.normalized()


def _indexed_name(obj, key, number):
    # A numbered marker may have Blender's .001 suffix when several layouts are open.
    label = LABELS[obj[TAG]]
    if key not in obj or obj.name.rsplit('.', 1)[0] == f'{label} {obj[key]}':
        obj.name = f'{label} {number}'
    obj[key] = number


def _lights_before(collection, marker=None):
    fields = ('light1', 'light2', 'light3', 'light4')
    for seat in reversed(_records(collection, POSITIONS)):
        if marker is not None and seat[ORDER] >= marker[ORDER]:
            continue
        if seat[FIELD + 'illumination_explicit']:
            return {field: seat[FIELD + field] for field in fields}
    return dict(zip(fields, range(4)))


def _new_marker(context, collection, record):
    tag, values = record['tag'], record['values']
    obj = bpy.data.objects.new(LABELS[tag], None)
    collection.objects.link(obj)
    obj[TAG] = tag
    obj[SOURCE] = record['id']
    obj[ORDER] = serial = collection['next_order']
    collection['next_order'] = serial + 1
    obj.show_in_front = True
    obj.show_name = True
    obj.empty_display_size = 0.13
    obj.empty_display_type = 'PLAIN_AXES'
    obj.lock_scale = (True,) * 3
    obj.lock_rotation = (True, True, tag not in POSITIONS)
    if 'x' in values:
        obj.location = (values['x'], values['y'], values['z'])
    elif tag not in LINKS:
        # Keep nonspatial controls nearby even after a long list of seat or path coordinates.
        i = sum('x' not in cfg.SCHEMAS[marker[TAG]] and marker[TAG] not in LINKS
                for marker in _records(collection)) - 1
        obj.location = context.scene.cursor.location + Vector((0.25 * (i % 8), 0, 0.25 * (1 + i // 8)))
        obj.lock_location = (True,) * 3
    else:
        obj.lock_location = (True,) * 3
    if tag in POSITIONS:
        obj.rotation_euler.z = -math.radians(math.remainder(values['heading'], 360))
        obj['omsi_original_heading'] = values['heading']
        _indexed_name(obj, SEAT, len(_records(collection, POSITIONS)) - 1)
    if tag == 'pathpnt':
        _indexed_name(obj, POINT, collection['point_count'])
        collection['point_count'] += 1
    if tag == 'stepsoundpack':
        _indexed_name(obj, PACK, collection['pack_count'])
        collection['pack_count'] += 1
    for key, value in values.items():
        if key not in {'x', 'y', 'z', 'heading', 'start', 'end'}:
            obj[FIELD + key] = value
    if 'x' in values:
        obj['omsi_original_location'] = list(obj.location)
        obj['omsi_original_xyz'] = [values[key] for key in 'xyz']
    if tag in LINKS:
        obj.empty_display_type = 'CIRCLE'
        obj.empty_display_size = 0.10
        obj.show_name = False
    return obj


def _remember_headings(context, objects):
    context.view_layer.update()
    for obj in objects:
        if obj[TAG] in POSITIONS:
            obj['omsi_original_forward'] = list(passenger_forward(obj))


def _bind_link(obj, points, start, end):
    for name, index, influence in [('start', start, 1.0), ('end', end, 0.5)]:
        constraint = obj.constraints.new('COPY_LOCATION')
        constraint.name = name
        constraint.influence = influence
        if 0 <= index < len(points):
            constraint.target = points[index]


def _link_targets(obj):
    return tuple(obj.constraints[name].target if name in obj.constraints else None
                 for name in ('start', 'end'))


def link_points(obj):
    a, b = _link_targets(obj)
    if a is not None and b is not None:
        return a.matrix_world.translation, b.matrix_world.translation
    return None


def _new_layout(context, kind, name, data):
    records = cfg.parse(kind, data) if data else []
    collection = bpy.data.collections.new(name)
    collection[KIND] = kind
    collection['original_cfg'] = base64.b64encode(data).decode('ascii')
    collection['source_name'] = name
    collection['next_order'] = collection['point_count'] = collection['pack_count'] = 0
    context.scene.collection.children.link(collection)
    root = bpy.data.objects.new(f'{name} · OMSI Layout', None)
    collection.objects.link(root)
    root[TAG] = ROOT
    root.empty_display_type = 'PLAIN_AXES'
    root.empty_display_size = 0.22
    root.show_name = True
    root.location = context.scene.cursor.location
    objects = [_new_marker(context, collection, record) for record in records]
    if kind == 'cabin':
        _remember_headings(context, objects)
    if kind == 'paths':
        points = _path_points(collection)
        for obj, record in zip(objects, records):
            if record['tag'] in LINKS:
                _bind_link(obj, points, record['values']['start'], record['values']['end'])
    _select(context, root)
    return collection


def _make_record(obj, indices, pack_count):
    tag = obj[TAG]
    values = {field: obj[FIELD + field] for field in cfg.SCHEMAS[tag]
              if field not in {'x', 'y', 'z', 'heading', 'start', 'end'}}
    if 'x' in cfg.SCHEMAS[tag]:
        values.update((key, original if current == baseline else current)
                      for key, current, baseline, original in zip(
                          'xyz', obj.matrix_world.translation, obj['omsi_original_location'], obj['omsi_original_xyz']))
    if tag in POSITIONS:
        forward = passenger_forward(obj)
        if not forward.length:
            raise ValueError(f'{obj.name}: facing must have a horizontal direction')
        if list(forward) == list(obj['omsi_original_forward']):
            values['heading'] = obj['omsi_original_heading']
        else:
            values['heading'] = math.degrees(math.atan2(forward.x, forward.y))
    if tag in LINKS:
        a, b = _link_targets(obj)
        if a not in indices or b not in indices:
            raise ValueError(f'{obj.name}: missing an endpoint in this layout')
        values['start'], values['end'] = indices[a], indices[b]
        if not -1 <= values['step_sound'] < pack_count:
            raise ValueError(f'{obj.name}: step sound pack {values["step_sound"]} does not exist')
    return {'id': obj[SOURCE], 'tag': tag, 'values': values}


def _export_bytes(context, collection):
    context.view_layer.update()
    kind = collection[KIND]
    # Blender appends native duplicates to the collection and copies their IDs.
    # Keep the first marker for each order; only later occurrences are new CFG records.
    originals = {}
    copies = []
    for obj in collection.objects:
        if ORDER not in obj:
            continue
        if _owner(obj) != collection:
            raise ValueError('A record belongs to more than one OMSI layout.')
        order = obj[ORDER]
        if order in originals:
            copies.append(obj)
        else:
            originals[order] = obj
    retained = [originals[order] for order in sorted(originals)]
    points = [obj for obj in retained if obj[TAG] == 'pathpnt']
    if [obj[POINT] for obj in points] != list(range(collection['point_count'])):
        raise ValueError('Path point numbering has changed outside the panel. Undo and use Remove Record instead.')
    packs = [obj for obj in retained if obj[TAG] == 'stepsoundpack']
    if [obj[PACK] for obj in packs] != list(range(collection['pack_count'])):
        raise ValueError('Step sound pack numbering has changed outside the panel. Undo and use Remove Record instead.')
    points.extend(obj for obj in copies if obj[TAG] == 'pathpnt')
    indices = {obj: i for i, obj in enumerate(points)}
    pack_count = len(packs) + sum(obj[TAG] == 'stepsoundpack' for obj in copies)
    records = [_make_record(obj, indices, pack_count) for obj in retained]
    for obj in copies:
        record = _make_record(obj, indices, pack_count)
        record['id'] = -1
        records.append(record)
    return cfg.render(kind, base64.b64decode(collection['original_cfg']), records)


def _write_cfg(path, data):
    # Target the file behind a user-selected symlink, matching ordinary save behavior.
    path = path.resolve()
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f'.{path.name}.', delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            if mode is not None:
                temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class OMSI_OT_cabin_paths_new(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_new'
    bl_label = 'New OMSI Layout'
    bl_options = {'REGISTER', 'UNDO'}
    kind: EnumProperty(items=KINDS)

    def execute(self, context):
        _new_layout(context, self.kind, 'passengercabin' if self.kind == 'cabin' else 'paths', b'')
        return {'FINISHED'}


class OMSI_OT_cabin_paths_import(bpy.types.Operator, ImportHelper):
    bl_idname = 'omsi.cabin_paths_import'
    bl_label = 'Import OMSI Cabin or Paths'
    bl_options = {'REGISTER', 'UNDO'}
    kind: EnumProperty(items=KINDS, options={'HIDDEN'})
    filter_glob: StringProperty(default='*.cfg', options={'HIDDEN'})

    def execute(self, context):
        file = Path(self.filepath)
        try:
            _new_layout(context, self.kind, file.stem, file.read_bytes())
        except (ValueError, OSError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class OMSI_OT_cabin_paths_export(bpy.types.Operator, ExportHelper):
    bl_idname = 'omsi.cabin_paths_export'
    bl_label = 'Export Selected OMSI Layout'
    filename_ext = '.cfg'
    filter_glob: StringProperty(default='*.cfg', options={'HIDDEN'})
    collection_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return selected_layout(context) is not None

    def invoke(self, context, event):
        collection = selected_layout(context)
        self.collection_name = collection.name
        self.filepath = collection['source_name'] + '.cfg'
        return super().invoke(context, event)

    def execute(self, context):
        collection = selected_layout(context)
        if collection is None or (self.collection_name and self.collection_name != collection.name):
            self.report({'ERROR'}, 'Select a single OMSI layout before exporting.')
            return {'CANCELLED'}
        try:
            _write_cfg(Path(self.filepath), _export_bytes(context, collection))
        except (KeyError, TypeError, ValueError, OSError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class OMSI_OT_cabin_paths_add(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_add'
    bl_label = 'Add OMSI Record'
    bl_options = {'REGISTER', 'UNDO'}
    tag: StringProperty(options={'HIDDEN'})
    standing: BoolProperty(options={'HIDDEN'})

    def execute(self, context):
        collection = selected_layout(context)
        if collection is None or self.tag not in _add_tags(collection[KIND]):
            self.report({'ERROR'}, 'Select the layout that accepts this record.')
            return {'CANCELLED'}
        if self.tag in {'linktonextveh', 'linktoprevveh'} and _records(collection, {self.tag}):
            self.report({'ERROR'}, 'This vehicle link already exists. Select it to edit its point number.')
            return {'CANCELLED'}
        record = cfg.new_record(self.tag)
        if 'x' in record['values']:
            record['values'].update(zip('xyz', context.scene.cursor.location))
        if self.tag in POSITIONS:
            record['values'].update(_lights_before(collection))
            if not self.standing:
                record['values']['height'] = 0.45
        obj = _new_marker(context, collection, record)
        if self.tag in POSITIONS:
            _remember_headings(context, (obj,))
        _select(context, obj)
        return {'FINISHED'}


def _add_tags(kind):
    if kind == 'paths':
        return ('pathpnt', 'stepsoundpack')
    return tuple(tag for tag in LABELS if tag not in LINKS | {'pathpnt', 'stepsoundpack'})


def _selected_points(context):
    dst = context.active_object
    objects = context.selected_objects
    if len(objects) != 2 or dst not in objects or any(obj.get(TAG) != 'pathpnt' for obj in objects):
        return None
    src = next(obj for obj in objects if obj != dst)
    collection = _owner(dst)
    if collection is not None and collection == _owner(src):
        return collection, src, dst
    return None


class OMSI_OT_cabin_paths_connect(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_connect'
    bl_label = 'Connect Path Points'
    bl_description = 'Select two points in a path layout; the active point is the destination'
    bl_options = {'REGISTER', 'UNDO'}
    one_way: BoolProperty()

    @classmethod
    def poll(cls, context):
        return _selected_points(context) is not None

    def execute(self, context):
        collection, src, dst = _selected_points(context)
        obj = _new_marker(context, collection, cfg.new_record('pathlink_oneway' if self.one_way else 'pathlink'))
        points = _path_points(collection)
        _bind_link(obj, points, points.index(src), points.index(dst))
        _select(context, obj)
        return {'FINISHED'}


class OMSI_OT_cabin_paths_pick_point(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_pick_point'
    bl_label = 'Copy Selected Path Point Number'
    bl_description = 'Select a path point, then Shift-select the cabin record to copy its number'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj in context.selected_objects and _owner(obj) is not None
                and obj.get(TAG) in REFS and len(context.selected_objects) == 2
                and any(p.get(TAG) == 'pathpnt' and _owner(p) is not None for p in context.selected_objects))

    def execute(self, context):
        point = next(obj for obj in context.selected_objects if obj.get(TAG) == 'pathpnt')
        record = context.active_object
        record[FIELD + 'point'] = point[POINT]
        _select(context, record)
        return {'FINISHED'}


def _record_to_remove(context):
    collection = selected_layout(context)
    obj = context.active_object
    if collection and obj in context.selected_objects and obj and ORDER in obj and _owner(obj) == collection:
        return collection, obj
    return None


def _incident(collection, obj):
    return [link for link in _records(collection, LINKS) if obj in _link_targets(link)]


class OMSI_OT_cabin_paths_remove(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_remove'
    bl_label = 'Remove OMSI Record'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _record_to_remove(context) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        selection = _record_to_remove(context)
        if not selection:
            return
        collection, obj = selection
        self.layout.label(text=f'Remove {obj.name}?', icon='ERROR')
        if obj[TAG] == 'pathpnt':
            last = len(_path_points(collection)) - 1
            index = obj[POINT]
            self.layout.label(text=f'{len(_incident(collection, obj))} connected link(s) will be removed.')
            if index < last:
                self.layout.label(text=f'Points {index + 1}–{last} become {index}–{last - 1}.')
            self.layout.label(text='Cabin files will not be changed.')
        elif obj[TAG] in POSITIONS:
            self.layout.label(text='Later seats will be renumbered.')
        elif obj[TAG] == 'stepsoundpack':
            self.layout.label(text='Links with this pack will use no step sound.')
            self.layout.label(text='Later packs will be renumbered.')

    def execute(self, context):
        selection = _record_to_remove(context)
        if not selection:
            return {'CANCELLED'}
        collection, obj = selection
        tag = obj[TAG]
        if tag == 'pathpnt':
            for link in _incident(collection, obj):
                bpy.data.objects.remove(link, do_unlink=True)
        elif tag == 'stepsoundpack':
            index = obj[PACK]
            for link in _records(collection, LINKS):
                value = link[FIELD + 'step_sound']
                if value >= index:
                    link[FIELD + 'step_sound'] = -1 if value == index else value - 1
        bpy.data.objects.remove(obj, do_unlink=True)
        if tag == 'stepsoundpack':
            packs = _records(collection, {'stepsoundpack'})
            for i, pack in enumerate(packs):
                _indexed_name(pack, PACK, i)
            collection['pack_count'] = len(packs)
        if tag == 'pathpnt':
            points = _path_points(collection)
            for i, point in enumerate(points):
                _indexed_name(point, POINT, i)
            collection['point_count'] = len(points)
        elif tag in POSITIONS:
            for i, seat in enumerate(_records(collection, POSITIONS)):
                _indexed_name(seat, SEAT, i)
        root = next((marker for marker in collection.objects if marker.get(TAG) == ROOT), None)
        if root and context.view_layer.objects.get(root.name) is not None and root.visible_get():
            _select(context, root)
        else:
            layer = context.view_layer.layer_collection.children.get(collection.name)
            if layer:
                context.view_layer.active_layer_collection = layer
        return {'FINISHED'}


class OMSI_OT_cabin_paths_toggle_lights(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_toggle_lights'
    bl_label = 'Override Interior Lights'
    bl_description = 'Toggle an explicit light list for this position, starting from the inherited lights'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj in context.selected_objects and obj.get(TAG) in POSITIONS
                and _owner(obj) is not None)

    def execute(self, context):
        obj = context.active_object
        field = FIELD + 'illumination_explicit'
        if not obj[field]:
            for key, value in _lights_before(_owner(obj), obj).items():
                obj[FIELD + key] = value
        obj[field] = not obj[field]
        return {'FINISHED'}


class OMSI_OT_cabin_paths_sound_file(bpy.types.Operator):
    bl_idname = 'omsi.cabin_paths_sound_file'
    bl_label = 'Edit Step Sound File'
    bl_options = {'REGISTER', 'UNDO'}
    index: IntProperty(default=-1, options={'HIDDEN'})
    remove: BoolProperty(options={'HIDDEN'})
    filename: StringProperty(name='Sound File')

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj in context.selected_objects and obj.get(TAG) == 'stepsoundpack'

    def invoke(self, context, event):
        if self.remove:
            return self.execute(context)
        files = context.active_object[FIELD + 'files'].splitlines()
        self.filename = files[self.index] if 0 <= self.index < len(files) else ''
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        obj = context.active_object
        files = obj[FIELD + 'files'].splitlines()
        if self.remove and 0 <= self.index < len(files):
            files.pop(self.index)
        elif not self.remove and self.filename.strip() and len(self.filename.splitlines()) == 1:
            if 0 <= self.index < len(files):
                files[self.index] = self.filename
            else:
                files.append(self.filename)
        else:
            self.report({'ERROR'}, 'Enter a non-empty filename on a single line.')
            return {'CANCELLED'}
        obj[FIELD + 'files'] = '\n'.join(files)
        return {'FINISHED'}


class VIEW3D_MT_omsi_cabin_paths_add(bpy.types.Menu):
    bl_label = 'Add OMSI Record'

    def draw(self, context):
        collection = selected_layout(context)
        if not collection:
            return
        for tag in _add_tags(collection[KIND]):
            if tag == 'passpos':
                self.layout.operator('omsi.cabin_paths_add', text='Passenger Seat').tag = tag
                op = self.layout.operator('omsi.cabin_paths_add', text='Standing Passenger')
                op.tag, op.standing = tag, True
            else:
                self.layout.operator('omsi.cabin_paths_add', text=LABELS[tag]).tag = tag


class VIEW3D_PT_omsi_cabin_paths(bpy.types.Panel):
    bl_label = 'Passenger Cabin & Paths'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'OMSI'

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.operator('omsi.cabin_paths_import', text='Import Cabin').kind = 'cabin'
        row.operator('omsi.cabin_paths_import', text='Import Paths').kind = 'paths'
        row = layout.row(align=True)
        row.operator('omsi.cabin_paths_new', text='New Cabin').kind = 'cabin'
        row.operator('omsi.cabin_paths_new', text='New Paths').kind = 'paths'
        if OMSI_OT_cabin_paths_pick_point.poll(context):
            layout.operator('omsi.cabin_paths_pick_point', text='Copy Selected Point Number')
        collection = selected_layout(context)
        if not collection:
            layout.label(text='Select one OMSI layout or its markers.')
            return
        layout.label(text=collection.name, icon='OUTLINER_COLLECTION')
        layout.operator('omsi.cabin_paths_export', text='Export Selected Layout', icon='EXPORT')
        layout.menu('VIEW3D_MT_omsi_cabin_paths_add', icon='ADD')
        if collection[KIND] == 'paths':
            row = layout.row(align=True)
            row.operator('omsi.cabin_paths_connect', text='Connect One-Way').one_way = True
            row.operator('omsi.cabin_paths_connect', text='Connect Both Ways').one_way = False
        obj = context.active_object
        if obj is None or obj not in context.selected_objects or ORDER not in obj or _owner(obj) != collection:
            return
        tag = obj[TAG]
        box = layout.box()
        box.label(text=LABELS[tag])
        if tag in POSITIONS:
            pose = 'Seated' if is_seated(obj[FIELD + 'height']) else 'Standing'
            box.label(text=f'{pose} · Seat {obj[SEAT]}')
            box.prop(obj, 'rotation_euler', index=2, text='Z Rotation')
        if tag == 'pathpnt':
            box.label(text=f'Path Point {obj[POINT]}')
        if tag in LINKS:
            a, b = _link_targets(obj)
            arrow = '→' if tag == 'pathlink_oneway' else '↔'
            box.label(text=f'{a.get(POINT, "?") if a else "?"} {arrow} {b.get(POINT, "?") if b else "?"}')
        if tag in REFS:
            box.label(text='Shift-select this record after selecting a point to copy its number.')
        if 'x' in cfg.SCHEMAS[tag]:
            box.column(align=True).prop(obj, 'location', text='Position')
        inherited_lights = (_lights_before(collection, obj)
                            if tag in POSITIONS and not obj[FIELD + 'illumination_explicit'] else {})
        for field in cfg.SCHEMAS[tag]:
            if field in {'x', 'y', 'z', 'heading', 'start', 'end', 'files'}:
                continue
            label = FIELD_LABELS.get(field, field.replace('_', ' ').capitalize())
            if field == 'illumination_explicit':
                icon = 'CHECKBOX_HLT' if obj[FIELD + field] else 'CHECKBOX_DEHLT'
                box.operator('omsi.cabin_paths_toggle_lights', text=label, icon=icon)
                continue
            if field in inherited_lights:
                if field == 'light1':
                    numbers = ', '.join(str(value) for value in inherited_lights.values())
                    box.label(text=f'Inherited Lights: {numbers}')
                continue
            box.prop(obj, f'["{FIELD + field}"]', text=label)
        if tag == 'stepsoundpack':
            box.label(text=f'Pack {_records(collection, {tag}).index(obj)}')
            for i, name in enumerate(obj[FIELD + 'files'].splitlines()):
                row = box.row(align=True)
                row.operator('omsi.cabin_paths_sound_file', text=name).index = i
                op = row.operator('omsi.cabin_paths_sound_file', text='', icon='X')
                op.index, op.remove = i, True
            box.operator('omsi.cabin_paths_sound_file', text='Add Sound File', icon='ADD').index = -1
        box.operator('omsi.cabin_paths_remove', text='Remove Record', icon='REMOVE')


def _arrow(vertices, start, end, head_length):
    vertices.extend((start, end))
    delta = end - start
    if not delta.length:
        return
    size = min(head_length, 0.35 * delta.length)
    direction = delta.normalized()
    side = direction.cross(Vector((0, 0, 1))).normalized()
    if not side.length:
        side = Vector((1, 0, 0))
    base = end - direction * size
    vertices.extend((base + side * size * 0.45, end, end, base - side * size * 0.45))


def _draw_viewport():
    context = bpy.context
    if context.space_data is None or not context.space_data.overlay.show_overlays:
        return
    groups = {'two': [], 'one': [], 'standing': [], 'seated': []}
    for obj in context.visible_objects:
        tag = obj.get(TAG)
        if tag in LINKS:
            a, b = _link_targets(obj)
            if not a or not b or not all(p.visible_get(viewport=context.space_data) for p in (a, b)):
                continue
            start, end = link_points(obj)
            if tag == 'pathlink_oneway':
                _arrow(groups['one'], start, end, 0.22)
            else:
                groups['two'].extend((start, end))
        elif tag in POSITIONS:
            seated = is_seated(obj[FIELD + 'height'])
            origin = obj.matrix_world.translation
            forward = passenger_forward(obj)
            vertices = groups['seated' if seated else 'standing']
            _arrow(vertices, origin, origin + 0.32 * forward, 0.12)
            top = origin + Vector((0, 0, 0.22))
            if seated:
                back = origin - 0.15 * forward
                vertices.extend((origin, back, back, back + Vector((0, 0, 0.22))))
            else:
                vertices.extend((origin, top))
    if not any(groups.values()):
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    for name, color in [('two', (0.28, 0.72, 1, 1)), ('one', (1, 0.68, 0.16, 1)),
                        ('standing', (0.3, 1, 0.56, 1)), ('seated', (0.64, 0.75, 1, 1))]:
        if groups[name]:
            shader.bind()
            shader.uniform_float('color', color)
            batch_for_shader(shader, 'LINES', {'pos': groups[name]}).draw(shader)


CLASSES = (
    OMSI_OT_cabin_paths_new, OMSI_OT_cabin_paths_import, OMSI_OT_cabin_paths_export,
    OMSI_OT_cabin_paths_add, OMSI_OT_cabin_paths_connect, OMSI_OT_cabin_paths_pick_point,
    OMSI_OT_cabin_paths_remove, OMSI_OT_cabin_paths_toggle_lights, OMSI_OT_cabin_paths_sound_file,
    VIEW3D_MT_omsi_cabin_paths_add,
    VIEW3D_PT_omsi_cabin_paths,
)


def register():
    global _draw_handler
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if not bpy.app.background:
        _draw_handler = bpy.types.SpaceView3D.draw_handler_add(_draw_viewport, (), 'WINDOW', 'POST_VIEW')


def unregister():
    global _draw_handler
    if _draw_handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handler, 'WINDOW')
        _draw_handler = None
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)

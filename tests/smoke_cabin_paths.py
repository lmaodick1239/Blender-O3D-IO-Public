"""Run: blender -b -t 1 --factory-startup --python-exit-code 1 --python tests/smoke_cabin_paths.py"""
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_support import load_addon


def select(*objects):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[-1]


def export(file):
    assert bpy.ops.omsi.cabin_paths_export(filepath=str(file)) == {'FINISHED'}
    return file.read_bytes()


def assert_rejected(marker, file, reason):
    original = file.read_bytes()
    select(marker)
    try:
        assert bpy.ops.omsi.cabin_paths_export(filepath=str(file)) == {'CANCELLED'}
    except RuntimeError as error:
        assert reason.lower() in str(error).lower(), str(error)
    assert file.read_bytes() == original


def test_new_cabin(panel, cfg, out):
    assert bpy.ops.omsi.cabin_paths_new(kind='cabin') == {'FINISHED'}
    expected = []
    for tag in panel._add_tags('cabin'):
        assert bpy.ops.omsi.cabin_paths_add(tag=tag, standing=(tag == 'passpos')) == {'FINISHED'}
        expected.append(tag)
        obj = bpy.context.object
        if tag == 'passpos':
            assert obj[panel.SEAT] == 0 and not panel.is_seated(obj[panel.FIELD + 'height'])
            obj[panel.FIELD + 'illumination_explicit'] = True
            obj[panel.FIELD + 'light1'] = 7
            obj[panel.FIELD + 'switch_var'] = 'seat_down'
            obj[panel.FIELD + 'taken_var'] = 'seat_taken'
            obj.rotation_euler.z = -math.pi / 2
        elif tag == 'drivpos':
            assert obj[panel.SEAT] == 1 and panel.is_seated(obj[panel.FIELD + 'height'])
            assert obj[panel.FIELD + 'light1'] == 7
            first = panel._records(panel.selected_layout(bpy.context), {'passpos'})[0]
            first[panel.FIELD + 'light1'] = 9
            assert bpy.ops.omsi.cabin_paths_toggle_lights() == {'FINISHED'}
            assert obj[panel.FIELD + 'light1'] == 9 and obj[panel.FIELD + 'illumination_explicit']
            assert bpy.ops.omsi.cabin_paths_toggle_lights() == {'FINISHED'}
        elif tag == 'entry':
            assert 'heading' not in cfg.SCHEMAS[tag]
            obj[panel.FIELD + 'with_button'] = True
            obj[panel.FIELD + 'no_ticket_sale'] = True
        elif tag.endswith('_2'):
            obj[panel.FIELD + 'parent'] = 'door_hinge'
    records = cfg.parse('cabin', export(out))
    assert [record['tag'] for record in records] == expected
    values = {record['tag']: record['values'] for record in records}
    assert values['passpos']['switch_var'] == 'seat_down' and values['passpos']['taken_var'] == 'seat_taken'
    assert math.isclose(values['passpos']['heading'], 90, abs_tol=1e-5)
    assert values['drivpos']['light1'] == 9 and not values['drivpos']['illumination_explicit']
    assert values['entry']['with_button'] and values['entry']['no_ticket_sale']
    assert values['ticket_sale_money_point_2']['parent'] == values['ticket_sale_change_point_2']['parent'] == 'door_hinge'


def duplicate(obj):
    select(obj)
    assert bpy.ops.object.duplicate() == {'FINISHED'}
    copy = bpy.context.object
    assert copy != obj
    return copy


def test_duplicate_markers(panel, cfg, tmp, out):
    cabin = tmp / 'duplicate_cabin.cfg'
    cabin.write_bytes(b'[passpos]\n0\n0\n0\n0.45\n0\n[entry]\n0\n[entry]\n1\n')
    assert bpy.ops.omsi.cabin_paths_import(kind='cabin', filepath=str(cabin)) == {'FINISHED'}
    layout = panel.selected_layout(bpy.context)
    seat = next(obj for obj in layout.objects if obj.get(panel.TAG) == 'passpos')
    a = duplicate(seat)
    a.location.x = 2
    a.rotation_euler.z = -math.pi / 2
    a[panel.FIELD + 'switch_var'] = 'seat_down'
    b = duplicate(seat)
    b.location.x = 3
    ids = [tuple(obj[key] for key in (panel.ORDER, panel.SOURCE, panel.SEAT)) for obj in (seat, a, b)]
    assert ids[0] == ids[1] == ids[2]
    assert bpy.ops.omsi.cabin_paths_add(tag='drivpos') == {'FINISHED'}
    output = export(out)
    records = cfg.parse('cabin', output)
    assert [r['tag'] for r in records] == ['passpos', 'entry', 'entry', 'drivpos', 'passpos', 'passpos']
    assert [r['values']['point'] for r in records[1:3]] == [0, 1]
    assert [r['values']['x'] for r in records[-2:]] == [2, 3]
    assert records[-2]['values']['switch_var'] == 'seat_down'
    assert math.isclose(records[-2]['values']['heading'], 90, abs_tol=1e-5)
    assert [tuple(obj[key] for key in (panel.ORDER, panel.SOURCE, panel.SEAT)) for obj in (seat, a, b)] == ids
    assert export(out) == output

    paths = tmp / 'duplicate_paths.cfg'
    paths.write_bytes(b'[stepsoundpack]\n1\noriginal.wav\n[pathpnt]\n0\n0\n0\n[pathpnt]\n0\n1\n0\n'
                      b'[next_stepsound]\n0\n[pathlink_oneway]\n0\n1\n')
    assert bpy.ops.omsi.cabin_paths_import(kind='paths', filepath=str(paths)) == {'FINISHED'}
    layout = panel.selected_layout(bpy.context)
    original = next(obj for obj in layout.objects if obj.get(panel.TAG) == 'pathpnt')
    pack = next(obj for obj in layout.objects if obj.get(panel.TAG) == 'stepsoundpack')
    link = next(obj for obj in layout.objects if obj.get(panel.TAG) == 'pathlink_oneway')
    point_copy = duplicate(original)
    point_copy.location.y = 2
    pack_copy = duplicate(pack)
    pack_copy[panel.FIELD + 'files'] = 'duplicate.wav'
    link_copy = duplicate(link)
    link_copy.constraints['end'].target = point_copy
    link_copy[panel.FIELD + 'step_sound'] = 1
    records = cfg.parse('paths', export(out))
    assert [r['tag'] for r in records] == [
        'stepsoundpack', 'pathpnt', 'pathpnt', 'pathlink_oneway', 'pathpnt', 'stepsoundpack', 'pathlink_oneway']
    assert [r['values']['y'] for r in records if r['tag'] == 'pathpnt'] == [0, 1, 2]
    assert [r['values']['files'] for r in records if r['tag'] == 'stepsoundpack'] == ['original.wav', 'duplicate.wav']
    assert [(r['values']['start'], r['values']['end'], r['values']['step_sound'])
            for r in records if r['tag'] == 'pathlink_oneway'] == [(0, 1, 0), (0, 2, 1)]


def main(tmp):
    addon = load_addon()
    addon.register()
    assert hasattr(bpy.types, 'VIEW3D_PT_omsi_cabin_paths'), 'Passenger Cabin & Paths panel was not registered'
    panel = addon.o3d_io.omsi_cabin_panel
    cfg = addon.o3d_io.omsi_cabin_paths
    cabin = tmp / 'cab.cfg'
    cabin.write_bytes(b'Cabine caf\xe9\r\n[drivpos]\r\n0\r\n3\r\n1\r\n0.5\r\n0\r\n\r\n'
                      b'[passpos]\r\n0.100000001\r\n2\r\n1\r\n0.01\r\n90\r\n\r\n[entry]\r\n1\r\n')
    paths = tmp / 'walk.cfg'
    paths.write_bytes(b'[pathpnt]\n0\n0\n0\n\n[pathpnt]\n0\n1\n0\n\n[pathlink_oneway]\n0\n1\n')
    out = tmp / 'out.cfg'
    assert bpy.ops.omsi.cabin_paths_import(kind='cabin', filepath=str(cabin)) == {'FINISHED'}
    assert export(out) == cabin.read_bytes()
    cabin_layout = panel.selected_layout(bpy.context)
    place = next(obj for obj in cabin_layout.objects if obj.get(panel.TAG) == 'passpos')
    door = next(obj for obj in cabin_layout.objects if obj.get(panel.TAG) == 'entry')
    assert not panel.is_seated(place[panel.FIELD + 'height'])
    assert panel.is_seated(0.010001)
    assert (panel.passenger_forward(place) - Vector((1, 0, 0))).length < 1e-6
    select(place)
    place.location.y += 1
    moved = export(out)
    expected = cabin.read_bytes().replace(b'0.100000001\r\n2\r\n', b'0.100000001\r\n3.0\r\n', 1)
    assert moved == expected, (moved, expected)
    place.rotation_euler.z = 0
    assert cfg.parse('cabin', export(out))[1]['values']['heading'] == 0
    assert (panel.passenger_forward(place) - Vector((0, 1, 0))).length < 1e-6
    driver = next(obj for obj in cabin_layout.objects if obj.get(panel.TAG) == 'drivpos')
    driver.rotation_euler.z = -math.radians(0.000005)
    assert math.isclose(cfg.parse('cabin', export(out))[0]['values']['heading'], 0.000005, rel_tol=1e-6)

    assert bpy.ops.omsi.cabin_paths_import(kind='paths', filepath=str(paths)) == {'FINISHED'}
    assert export(out) == paths.read_bytes()
    path_layout = panel.selected_layout(bpy.context)
    points = [obj for obj in path_layout.objects if obj.get(panel.TAG) == 'pathpnt']
    assert path_layout != cabin_layout and len(points) == 2
    select(points[0], door)
    assert panel.selected_layout(bpy.context) is None
    assert not bpy.ops.omsi.cabin_paths_export.poll()
    assert bpy.ops.omsi.cabin_paths_pick_point() == {'FINISHED'}
    select(door)
    assert cfg.parse('cabin', export(out))[-1]['values']['point'] == 0
    assert paths.read_bytes().endswith(b'[pathlink_oneway]\n0\n1\n')

    assert bpy.ops.omsi.cabin_paths_new(kind='paths') == {'FINISHED'}
    bpy.context.scene.cursor.location = (0, 0, 0)
    assert bpy.ops.omsi.cabin_paths_add(tag='pathpnt') == {'FINISHED'}
    a = bpy.context.object
    bpy.context.scene.cursor.location = (0, 2, 0)
    assert bpy.ops.omsi.cabin_paths_add(tag='pathpnt') == {'FINISHED'}
    b = bpy.context.object
    select(a, b)
    assert bpy.ops.omsi.cabin_paths_connect(one_way=True) == {'FINISHED'}
    link = bpy.context.object
    assert [tuple(v) for v in panel.link_points(link)] == [(0, 0, 0), (0, 2, 0)]
    b.location.y = 3
    bpy.context.view_layer.update()
    assert tuple(panel.link_points(link)[1]) == (0, 3, 0)
    select(a, b)
    assert bpy.ops.omsi.cabin_paths_connect(one_way=False) == {'FINISHED'}
    records = cfg.parse('paths', export(out))
    assert [(r['tag'], r['values']['start'], r['values']['end']) for r in records[2:]] == [
        ('pathlink_oneway', 0, 1), ('pathlink', 0, 1)]
    select(link)
    assert bpy.ops.omsi.cabin_paths_add(tag='stepsoundpack') == {'FINISHED'}
    first_pack = bpy.context.object
    assert bpy.ops.omsi.cabin_paths_sound_file(filename='Step_01.wav') == {'FINISHED'}
    assert bpy.ops.omsi.cabin_paths_add(tag='stepsoundpack') == {'FINISHED'}
    assert bpy.ops.omsi.cabin_paths_sound_file(filename='Step_02.wav') == {'FINISHED'}
    link[panel.FIELD + 'step_sound'] = 0
    link[panel.FIELD + 'room_height'] = 2.5
    records = cfg.parse('paths', export(out))
    assert records[2]['values']['step_sound'] == 0
    assert records[2]['values']['room_height'] == 2.5
    assert records[4]['values']['files'] == 'Step_01.wav'
    pack_location = panel._owner(first_pack)
    pack_location.objects.unlink(first_pack)
    assert_rejected(link, out, 'sound pack numbering')
    pack_location.objects.link(first_pack)
    bpy.context.view_layer.update()
    link.constraints['end'].target = None
    assert_rejected(link, out, 'missing an endpoint')
    link.constraints['end'].target = b
    select(first_pack)
    assert bpy.ops.omsi.cabin_paths_remove() == {'FINISHED'}
    assert link[panel.FIELD + 'step_sound'] == -1
    pack_location.objects.unlink(b)
    assert_rejected(link, out, 'point numbering')
    pack_location.objects.link(b)
    bpy.context.view_layer.update()
    select(a)
    assert bpy.ops.omsi.cabin_paths_remove() == {'FINISHED'}
    assert [r['tag'] for r in cfg.parse('paths', export(out))] == ['pathpnt', 'stepsoundpack']
    assert b[panel.POINT] == 0
    select(door)
    assert cfg.parse('cabin', export(out))[-1]['values']['point'] == 0

    select(points[0])
    blend = tmp / 'layouts.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    paths.unlink()
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    assert export(out) == b'[pathpnt]\n0\n0\n0\n\n[pathpnt]\n0\n1\n0\n\n[pathlink_oneway]\n0\n1\n'
    test_new_cabin(panel, cfg, out)
    test_duplicate_markers(panel, cfg, tmp, out)
    addon.unregister()
    assert not hasattr(bpy.types, 'VIEW3D_PT_omsi_cabin_paths')


with TemporaryDirectory() as folder:
    main(Path(folder))
print('PASS: Passenger Cabin & Paths Blender smoke')

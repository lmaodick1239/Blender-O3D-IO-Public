"""Cabin and path CFG behavior, without importing Blender."""
import importlib.util
from pathlib import Path
import unittest


_spec = importlib.util.spec_from_file_location(
    'omsi_cabin_paths', Path(__file__).resolve().parents[1] / 'o3d_io' / 'omsi_cabin_paths.py')
codec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(codec)


CABIN = (
    b'Gr\xf6\xdfe\r\n[custom]\nopaque \x81\r'
    b'-<DISABLED>-\r\n[entry]\n99\n{withbutton}\r\n-<ENABLED>-\n'
    b'[drivpos]\n  -1.25000 comment\r\n+03,00\r2.5000\n.5\n-0\n'
    b'[illumination_interior]\n3\n2\n1\n-1\r\n'
    b'[passpos]\n0\n2\n1\n.01\n90\n folded \noccupied\n'
    b'[entry]\r\n2\r\n\n[exit]\n3\n\n{noticketsale}\r{withbutton}\n'
    b'[entry]\n4\n[linktonextveh]\n5\n[linktoprevveh]\n6\r'
    b'[stamper]\n7\n.1\n.2\n.3\n[ticket_sale]\n8\n.4\n.5\n.6\n'
    b'[ticket_sale_money_point]\n1\n2\n3\n4\n5\n'
    b'[ticket_sale_money_point_2]\n6\n7\n8\n9\n10\n K\xe4sse  \n'
    b'[ticket_sale_change_point]\n9\n8\n7\n6\n5\n'
    b'[ticket_sale_change_point_2]\n5\n4\n3\n2\n1\nWechsel')
PATHS = (
    b'paths\r\n[stepsoundpack]\r2  sample count\nfirst.wav\r\nT\xfcr.wav\n'
    b'[pathpnt]\n0\n0\n0\n[pathpnt]\n1\n2\n3\n[pathpnt]\n4\n5\n6\n'
    b'[pathlink]\r\n0\n1\n\n[next_stepsound]\n0  pack\r\n'
    b'-<DISABLED>-\n[next_roomheight]\n10\n-<ENABLED>-\n'
    b'[next_roomheight]\n1.2500 m\n[private]\ncomment\n'
    b'[pathlink_oneway]\n1\n2\n[pathlink]\n2\n0')


class CabinPathsTests(unittest.TestCase):
    def test_untouched_documents_preserve_every_byte(self):
        for kind, data in [('cabin', CABIN), ('paths', PATHS)]:
            with self.subTest(kind=kind):
                records = codec.parse(kind, data)
                self.assertEqual(codec.render(kind, data, records), data)

    def test_coordinate_edit_preserves_other_fields_and_suffix(self):
        records = codec.parse('cabin', CABIN)
        records[0]['values']['x'] = 4.5
        self.assertEqual(codec.render('cabin', CABIN, records),
                         CABIN.replace(b'  -1.25000 comment', b'  4.5 comment', 1))

    def test_utf_boms_survive_local_edits(self):
        for bom, encoding in [(b'\xff\xfe', 'utf-16-le'), (b'\xef\xbb\xbf', 'utf-8')]:
            with self.subTest(encoding=encoding):
                text = '[pathpnt]\r\n.75\r-0\n 3.0 Metres\r\n[future]\n乘客'
                data = bom + text.encode(encoding)
                records = codec.parse('paths', data)
                records[0]['values']['z'] = 2.25
                self.assertEqual(codec.render('paths', data, records),
                                 bom + text.replace('3.0', '2.25').encode(encoding))

    def test_cabin_fields_flags_and_lighting_follow_previous_entry_or_seat(self):
        records = codec.parse('cabin', CABIN)
        self.assertEqual([r['id'] for r in records], list(range(13)))
        self.assertEqual([r['tag'] for r in records], [
            'drivpos', 'passpos', 'entry', 'exit', 'entry', 'linktonextveh', 'linktoprevveh',
            'stamper', 'ticket_sale', 'ticket_sale_money_point',
            'ticket_sale_money_point_2', 'ticket_sale_change_point',
            'ticket_sale_change_point_2',
        ])
        driver, passenger, entry, exit_, second, next_, prev, stamper, sale, money, money2, change, change2 = [r['values'] for r in records]
        self.assertEqual(driver, dict(x=-1.25, y=3., z=2.5, height=.5, heading=0.,
                                      illumination_explicit=True, light1=3, light2=2, light3=1, light4=-1))
        self.assertEqual(passenger, dict(x=0., y=2., z=1., height=.01, heading=90.,
                                         illumination_explicit=False, light1=3, light2=2, light3=1,
                                         light4=-1, switch_var='folded', taken_var='occupied'))
        self.assertEqual(entry, dict(point=2, no_ticket_sale=True, with_button=True))
        self.assertEqual(second, dict(point=4, no_ticket_sale=False, with_button=False))
        self.assertEqual([exit_, next_, prev], [dict(point=3), dict(point=5), dict(point=6)])
        self.assertEqual(stamper, dict(point=7, x=.1, y=.2, z=.3))
        self.assertEqual(sale, dict(point=8, x=.4, y=.5, z=.6))
        self.assertEqual(money, dict(x=1., y=2., z=3., var1=4., var2=5.))
        self.assertEqual(money2, dict(x=6., y=7., z=8., var1=9., var2=10., parent=' Kässe'))
        self.assertEqual(change, dict(x=9., y=8., z=7., var1=6., var2=5.))
        self.assertEqual(change2, dict(x=5., y=4., z=3., var1=2., var2=1., parent='Wechsel'))

    def test_path_fields_link_state_and_ordered_sound_files(self):
        records = codec.parse('paths', PATHS)
        self.assertEqual([r['id'] for r in records], list(range(7)))
        self.assertEqual([r['tag'] for r in records], ['stepsoundpack', 'pathpnt', 'pathpnt',
                                                       'pathpnt', 'pathlink', 'pathlink_oneway', 'pathlink'])
        self.assertEqual(records[0]['values'], dict(files='first.wav\nTür.wav'))
        self.assertEqual(records[2]['values'], dict(x=1., y=2., z=3.))
        self.assertEqual([r['values'] for r in records[4:]], [
            dict(start=0, end=1, step_sound=-1, room_height=2.),
            dict(start=1, end=2, step_sound=0, room_height=1.25),
            dict(start=2, end=0, step_sound=0, room_height=1.25),
        ])

    def test_link_edit_changes_one_link_and_restores_shared_state(self):
        records = codec.parse('paths', PATHS)
        records[5]['values'].update(step_sound=-1, room_height=3.)
        output = codec.render('paths', PATHS, records)
        self.assertIn(b'[next_stepsound]\n-1  pack\r\n', output)
        self.assertIn(b'[next_roomheight]\n3.0 m\n[private]\ncomment\n', output)
        self.assertIn(b'-<DISABLED>-\n[next_roomheight]\n10\n-<ENABLED>-\n', output)
        self.assertEqual(codec.parse('paths', output), records)

    def test_toggling_flags_and_seat_lighting_preserves_inheritance(self):
        records = codec.parse('cabin', CABIN)
        records[0]['values']['light1'] = 5
        records[2]['values']['with_button'] = False
        records[4]['values']['with_button'] = True
        output = codec.render('cabin', CABIN, records)
        self.assertIn(b'[illumination_interior]\n5\n2\n1\n-1\r\n', output)
        self.assertIn(b'[exit]\n3\n\n{noticketsale}\r[entry]\n4\n{withbutton}\n', output)
        parsed = codec.parse('cabin', output)
        self.assertFalse(parsed[1]['values']['illumination_explicit'])
        self.assertEqual(parsed[1]['values']['light1'], 5)
        self.assertFalse(parsed[2]['values']['with_button'])
        self.assertTrue(parsed[4]['values']['with_button'])
        parsed[1]['values'].update(illumination_explicit=True, light1=-1)
        output = codec.render('cabin', output, parsed)
        self.assertIn(b'occupied\n[illumination_interior]\n-1\n2\n1\n-1\n[entry]', output)

    def test_removing_entry_removes_its_later_flags_not_unknown_bytes(self):
        source = b'[entry]\n0\n[entry]\n1\n[unknown]\r\nkeep bytes\r\n{withbutton}\n'
        records = codec.parse('cabin', source)
        output = codec.render('cabin', source, records[:1])
        self.assertEqual(output, b'[entry]\n0\n[unknown]\r\nkeep bytes\r\n')
        self.assertFalse(codec.parse('cabin', output)[0]['values']['with_button'])

    def test_sound_pack_edit_keeps_count_comment_and_unchanged_filename(self):
        records = codec.parse('paths', PATHS)
        records[0]['values']['files'] = 'first.wav\nÜber.wav\nthird.wav'
        output = codec.render('paths', PATHS, records)
        self.assertTrue(output.startswith(b'paths\r\n[stepsoundpack]\r3  sample count\n'
                                          b'first.wav\r\n\xdcber.wav\nthird.wav\n'))
        self.assertEqual(codec.parse('paths', output), records)

    def test_optional_variable_removal_does_not_capture_following_comment(self):
        data = b'[passpos]\n0\n0\n0\n.5\n0\nfolded\noccupied\ncomment\n[exit]\n1\n'
        records = codec.parse('cabin', data)
        records[0]['values']['taken_var'] = ''
        output = codec.render('cabin', data, records)
        self.assertIn(b'folded\n\ncomment\n', output)
        self.assertEqual(codec.parse('cabin', output), records)

    def test_authoring_from_empty_uses_deterministic_records(self):
        tags = {'cabin': ('drivpos', 'passpos', 'entry', 'exit', 'linktonextveh', 'linktoprevveh',
                          'stamper', 'ticket_sale', 'ticket_sale_money_point', 'ticket_sale_money_point_2',
                          'ticket_sale_change_point', 'ticket_sale_change_point_2'),
                'paths': ('stepsoundpack', 'pathpnt', 'pathlink_oneway', 'pathlink')}
        self.assertEqual(set(codec.SCHEMAS), set(tags['cabin'] + tags['paths']))
        for kind, names in tags.items():
            with self.subTest(kind=kind):
                records = [codec.new_record(tag) for tag in names]
                self.assertTrue(all(r['id'] == -1 for r in records))
                if kind == 'cabin':
                    records[0]['values'].update(illumination_explicit=True, light1=-1)
                    records[1]['values'].update(heading=90., switch_var='folded', taken_var='occupied')
                    records[2]['values'].update(point=7, no_ticket_sale=True, with_button=True)
                    records[-1]['values']['parent'] = 'Kasse'
                else:
                    records[0]['values']['files'] = 'a.wav\nb.wav'
                    records[2]['values'].update(step_sound=0, room_height=1.75)
                serialized = codec.render(kind, b'', records)
                self.assertEqual(codec.render(kind, b'', records), serialized)
                self.assertIn(b'\r\n', serialized)
                if kind == 'cabin':
                    self.assertIn(b'[illumination_interior]\r\n-1\r\n1\r\n2\r\n3\r\n', serialized)
                    self.assertIn(b'[entry]\r\n7\r\n{noticketsale}\r\n{withbutton}\r\n', serialized)
                    records[1]['values']['light1'] = -1  # inherits at read time
                else:
                    self.assertIn(b'[stepsoundpack]\r\n2\r\na.wav\r\nb.wav\r\n', serialized)
                    self.assertIn(b'[next_stepsound]\r\n0\r\n[next_roomheight]\r\n1.75\r\n', serialized)
                    self.assertIn(b'[next_stepsound]\r\n-1\r\n[next_roomheight]\r\n2.0\r\n', serialized)
                self.assertEqual(codec.parse(kind, serialized), [dict(r, id=i) for i, r in enumerate(records)])

    def test_new_record_can_precede_unterminated_disabled_tail(self):
        source = b'[entry]\n1\n-<DISABLED>-\n[entry]\n7'
        records = codec.parse('cabin', source) + [codec.new_record('entry')]
        output = codec.render('cabin', source, records)
        self.assertEqual(output, b'[entry]\n1\n[entry]\n0\n-<DISABLED>-\n[entry]\n7')
        self.assertEqual([r['values']['point'] for r in codec.parse('cabin', output)], [1, 0])

    def test_deletion_does_not_merge_bare_cr_and_lf_into_one_line_break(self):
        source = b'[passpos]\n0\n0\n0\n.5\n0\r[exit]\n1\n\ncaption\n[entry]\n0\n'
        seat, _, entry = codec.parse('cabin', source)
        rendered = codec.render('cabin', source, [seat, entry])
        self.assertIn(b'0\r\r\ncaption\n', rendered)
        self.assertEqual(codec.parse('cabin', rendered), [seat, dict(entry, id=1)])

    def test_append_is_not_consumed_by_a_truncated_sound_pack(self):
        source = b'[stepsoundpack]\n3 comment\nstep.wav'
        pack, = codec.parse('paths', source)
        new = codec.new_record('pathpnt')
        rendered = codec.render('paths', source, [pack, new])
        self.assertEqual(rendered, b'[stepsoundpack]\n1 comment\nstep.wav\n[pathpnt]\n0.0\n0.0\n0.0\n')
        self.assertEqual(codec.parse('paths', rendered), [pack, dict(new, id=1)])

    def test_append_is_not_consumed_by_a_truncated_orphan_light_block(self):
        source = b'[illumination_interior]\r\n0\r\n-1'
        entry = codec.new_record('entry')
        rendered = codec.render('cabin', source, [entry])
        self.assertTrue(rendered.startswith(source))
        self.assertEqual(codec.parse('cabin', rendered), [dict(entry, id=0)])

    def test_new_documents_support_unicode_beyond_windows_1252(self):
        record = codec.new_record('stepsoundpack')
        record['values']['files'] = '脚步.wav'
        data = codec.render('paths', b'', [record])
        self.assertEqual(codec.parse('paths', data), [dict(record, id=0)])

    def test_untouched_truncated_explicit_light_block_is_byte_identical(self):
        source = b'[drivpos]\r\n0\n0\n1\n.5\n10\n[illumination_interior]\r\n7'
        records = codec.parse('cabin', source)
        self.assertEqual(records[0]['values']['light1'], 7)
        self.assertEqual(codec.render('cabin', source, records), source)

    def test_appended_seat_cannot_consume_following_disabled_marker(self):
        source = b'[entry]\n1\n-<DISABLED>-\n[entry]\n7'
        records = codec.parse('cabin', source) + [codec.new_record('passpos')]
        output = codec.render('cabin', source, records)
        self.assertTrue(output.endswith(b'\n\n-<DISABLED>-\n[entry]\n7'))
        self.assertEqual(codec.parse('cabin', output), [records[0], dict(records[1], id=1)])

    def test_keyword_and_flag_markers_require_reference_spelling(self):
        data = b'[ENTRY]\n19\n [entry]\n13\n[entry] \n10\n[entry]\n4\n {withbutton}\n'
        self.assertEqual(codec.parse('cabin', data), [dict(id=0, tag='entry', values=dict(
            point=4, no_ticket_sale=False, with_button=False))])

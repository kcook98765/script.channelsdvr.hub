from dataclasses import replace
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr.guide_origin_labels import MAX_BYTES, label_for, labels_for, manage, prepare
from channels_dvr.guide_screen import _station
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.models import Channel, ChannelKey


class OriginsTest(unittest.TestCase):
    def setUp(self):
        self.server = DevelopmentConfig.from_address("192.0.2.10")
        self.row = Channel(ChannelKey(self.server.namespace,"Custom","gh101"),"101","Public TV")
        self.doc = dict(schema=1,lineup="Custom",channels=[dict(id="gh101",number="101",label="HDHomeRun")])
        self.raw = json.dumps(self.doc)

    def test_only_the_exact_lineup_channel_and_number_use_the_label(self):
        stored,count=prepare(self.raw,self.server,[self.row])
        self.assertEqual(1,count)
        labels=labels_for(stored,self.server)
        w=SimpleNamespace(strings=None,_source_label=lambda _key:"Custom")
        self.assertEqual(("101 Public TV","HDHomeRun"),_station(w,self.row,label_for(labels,self.row)))
        for different in (replace(self.row,number="102"),replace(self.row,key=replace(self.row.key,source_id="Other"))):
            self.assertIsNone(label_for(labels,different))
            self.assertEqual("Custom",_station(w,different,label_for(labels,different))[1])
        self.assertEqual({},labels_for(stored,DevelopmentConfig.from_address("192.0.2.11")))

    def test_reject_bad_foreign_duplicate_or_unsafe_maps(self):
        row=self.doc["channels"][0]
        for raw in (self.raw.replace('"schema": 1','"schema": 1, "schema": 1'),
                    json.dumps({**self.doc, "lineup": "Another"}),
                    json.dumps({**self.doc, "schema": True}),
                    json.dumps({**self.doc, "channels": [row, row]}),
                    json.dumps({**self.doc, "channels": [{**row, "label": "http://hidden/path"}]}),
                    json.dumps({**self.doc, "channels": [{**row, "label": "user@host"}]}),
                    " "*(MAX_BYTES+1)):
            with self.subTest(raw=raw[:72]),self.assertRaises(ValueError):
                prepare(raw,self.server,[self.row])

    def owner(self):
        return SimpleNamespace(_guide_runtime=SimpleNamespace(ready=True),
              guide=SimpleNamespace(repository=SimpleNamespace(channels=[self.row])),
              _development_config=self.server,_closed=False,_development_blocked=None,
              _route=object(),_chrome=SimpleNamespace(layout=object(),focus=lambda:None),
              _owns_input=lambda:True,_saved_config=lambda:self.server,
              get_setting=lambda key:True if key=="development_metadata_enabled" else "",
              t=lambda key,**kw:key,save_guide_origin_labels=Mock(return_value=True))

    def test_picker_only_reads_bounded_explicit_selection(self):
        for path,expected in (("/fixture/sources.json",True),("plugin://other/sources.json",False),("",False)):
            with self.subTest(path=path):
                w=self.owner()
                d=Mock()
                d.select.return_value=0
                d.browseSingle.return_value=path
                gui=SimpleNamespace(Dialog=lambda:d)
                vfs=Mock()
                vfs.File.return_value.readBytes.return_value=self.raw.encode()
                with patch.dict(sys.modules,xbmcvfs=vfs):manage(w,gui)
                self.assertEqual(expected,vfs.File.called)
                self.assertEqual(expected,w.save_guide_origin_labels.called)
                if expected:
                    vfs.File.return_value.readBytes.assert_called_once_with(MAX_BYTES+1)
                    vfs.File.return_value.close.assert_called_once()
                    data=w.save_guide_origin_labels.call_args.args[0]
                    self.assertEqual(label_for(labels_for(data,self.server),self.row),"HDHomeRun")

    def test_clear_restores_default_without_reading_a_file(self):
        w=self.owner()
        stored,_=prepare(self.raw,self.server,[self.row])
        w.get_setting=lambda key:True if key=="development_metadata_enabled" else stored
        d=Mock()
        d.select.return_value=1
        vfs=Mock()
        with patch.dict(sys.modules,xbmcvfs=vfs):manage(w,SimpleNamespace(Dialog=lambda:d))
        w.save_guide_origin_labels.assert_called_once_with("")
        vfs.File.assert_not_called()

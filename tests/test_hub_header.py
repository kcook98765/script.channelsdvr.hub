from types import SimpleNamespace
from unittest.mock import Mock
import unittest

from channels_dvr.hub_header import GUIDE_HEADER, HUB_HEADER, paint_header, weather_label


class HeaderWidgetsTests(unittest.TestCase):
    def test_guide_and_other_sections_use_the_same_time_format_and_temperature(self):
        kodi=SimpleNamespace(getCondVisibility=Mock(return_value=True),
                             getInfoLabel=Mock(side_effect=['','68°F']))
        values={'hub_header_clock':True,'hub_header_temperature':True}
        w=SimpleNamespace(view='Guide', _live_session=object(), utc_now=lambda:123,
                          get_setting=values.get, _label=Mock(),
                          _chrome=SimpleNamespace(control=lambda i:object()),
                          time_display=SimpleNamespace(clock=Mock(return_value='4:55 PM')))
        paint_header(w,kodi)
        w._label.assert_called_once_with(GUIDE_HEADER,'68°F  ·  4:55 PM')
        w.time_display.clock.assert_called_once_with(123)
        values['hub_header_clock'] = False
        kodi.getInfoLabel.side_effect = ['20 °C']
        paint_header(w,kodi)
        self.assertEqual(w._label.call_args.args,(GUIDE_HEADER,'20 °C'))
        values['hub_header_clock'] = True
        kodi.getCondVisibility.return_value = False
        paint_header(w,kodi)
        self.assertEqual(w._label.call_args.args,(GUIDE_HEADER,'4:55 PM'))
        kodi.getCondVisibility.return_value = True
        w.view='Recordings'
        w._label.reset_mock()
        kodi.getInfoLabel.side_effect=['20 °C']
        paint_header(w,kodi)
        w._label.assert_called_once_with(HUB_HEADER,'4:55 PM  ·  20 °C')
        values['hub_header_temperature']=values['hub_header_clock']=False
        paint_header(w,kodi)
        self.assertEqual(w._label.call_args.args,(HUB_HEADER,''))

    def test_missing_and_non_temperature_labels_are_hidden(self):
        for supplied in ('','N/A','[COLOR red]20°C[/COLOR]','45 Kbps','+5555°F'):
            with self.subTest(supplied=supplied):
                sdk=SimpleNamespace(getCondVisibility=lambda key:True,getInfoLabel=lambda key:supplied)
                self.assertEqual(weather_label(sdk),'')
        sdk=SimpleNamespace(getCondVisibility=Mock(return_value=False),getInfoLabel=Mock())
        self.assertEqual(weather_label(sdk),'')
        sdk.getInfoLabel.assert_not_called()

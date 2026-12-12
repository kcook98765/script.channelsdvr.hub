from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock,patch
from types import SimpleNamespace
from channels_dvr.models import Event,ChannelKey
from channels_dvr import guide_pass_review as review

class GuidePassReview(TestCase):
    when=1800000000
    event=Event('EP0001', ChannelKey('dvr','test-source','test-channel'),when,when+1800,'Test Series')

    def fixtures(self):
        row={'ID':'job-1','Time':self.when,'Duration':1800,'RuleID':'rule-8','Channels':['104'],
             'Airing':{'ProgramID':'EP0001','Time':self.when,'Channel':'104',
                       'DeviceID':'test-source','ChannelID':'test-channel'}}
        public={'id':'job-1','start_time':self.when,'end_time':self.when+1800,'rule_id':'rule-8',
                'item':{'program_id':'EP0001'}}
        rec=Mock()
        rec.verify_status.return_value={'version':'2026.10.24.0621'}
        rec.jobs.return_value=[row]
        rec.public_jobs.return_value=[public]
        rec.job_detail.return_value=deepcopy(row)
        rec.public_job_detail.return_value=deepcopy(public)
        s=Mock(verify_status=Mock(return_value='2026.10.24.0621'),
               rules=Mock(return_value=[{'ID':'rule-8'}]),
               rule_detail=Mock(return_value={'ID':'rule-8'}))
        return rec,s

    def test_verify_exact_read_only_relationship(self):
        r,s=self.fixtures()
        accepted=Mock(key='rule-8',supported=True)
        with patch.object(review,'rule_rows',return_value=(accepted,)),patch.object(review,'pass_family',return_value='series'):
            self.assertIs(review.related_series_rule(r,s,self.event,'104',self.when-120),accepted)
        s.rule_detail.assert_called_once_with('rule-8')
        r.cancel_job.assert_not_called()

    def test_stale_rule_or_wrong_station_cannot_reach_pass_review(self):
        for field,value in [('RuleID','wrong'),('Airing',{'ProgramID':'EP0001','Time':self.when,
                                                          'DeviceID':'second-source','ChannelID':'test-channel'})]:
            with self.subTest(field=field):
                r,s=self.fixtures()
                r.job_detail.return_value[field]=value
                self.assertIsNone(review.related_series_rule(r,s,self.event,'104',self.when-120))
                s.rules.assert_not_called()

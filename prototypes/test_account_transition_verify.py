import copy
import unittest
from account_transition_verify import verify


def examples():
    before={'login':'deck','uid':1000,'gid':1000,'home':'/home/deck','shell':'/bin/bash',
            'primary_group':'deck','supplementary_gids':[998,973], 'uid_owner_count':1,'other_transition_name_absent':True,
            'subuid':[[100000,65536]],'subgid':[[100000,65536]],
            'graph_root':'/home/deck/.local/share/containers/storage',
            'filesystem_uuid':'c58f708d-1f70-4436-9d4b-9f8eac4c1d84',
            'containers':{'arch-apps':'a'*64}}
    after=copy.deepcopy(before); after['login']='Neamii'
    return before,after


class TransitionVerificationTests(unittest.TestCase):
    def test_matching_identity_does_not_authorize(self):
        before,after=examples(); result=verify(before,after,'deck','Neamii')
        self.assertEqual(result['result'],'matched')
        self.assertFalse(result['authorizes_migration'])

    def test_each_changed_invariant_is_blocked(self):
        changes={'uid':1001,'gid':1001,'home':'/home/Neamii','shell':'/bin/sh','primary_group':'Neamii',
                 'supplementary_gids':[998],'subuid':[[200000,65536]],'subgid':[[200000,65536]],
                 'graph_root':'/home/Neamii/storage','filesystem_uuid':'other','containers':{'arch-apps':'b'*64}}
        for key,value in changes.items():
            with self.subTest(key=key):
                before,after=examples(); after[key]=value
                self.assertEqual(verify(before,after,'deck','Neamii')['result'],'blocked')

    def test_reordered_groups_and_ranges_match(self):
        before,after=examples(); before['subuid'].append([200000,100]); after['subuid']=[[200000,100],[100000,65536]]
        after['supplementary_gids']=[973,998]
        self.assertEqual(verify(before,after,'deck','Neamii')['result'],'matched')

    def test_unknown_invalid_or_ambiguous_data_is_blocked(self):
        cases=[('uid_owner_count',2),('other_transition_name_absent',False),('uid',True),('subuid',[[1,0]]),('subgid',[[1,3],[2,4]]),
               ('graph_root','../escape'),('containers',{}),('filesystem_uuid',''),('supplementary_gids',[998,998])]
        for key,value in cases:
            with self.subTest(key=key):
                before,after=examples(); after[key]=value
                self.assertEqual(verify(before,after,'deck','Neamii')['result'],'blocked')
        before,after=examples(); del after['uid']
        self.assertEqual(verify(before,after,'deck','Neamii')['result'],'blocked')
        before,after=examples(); after['extra']='unrecognized'
        self.assertEqual(verify(before,after,'deck','Neamii')['result'],'blocked')

    def test_wrong_target_is_blocked(self):
        before,after=examples()
        self.assertEqual(verify(before,after,'deck','SomeoneElse')['result'],'blocked')


if __name__=='__main__': unittest.main()

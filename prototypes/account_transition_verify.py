"""Experimental, read-only verification of supplied account snapshots.

Snapshots here are test data, not authoritative system observations. A match is
never permission to rename an account or update the operating system.
"""
import re
from pathlib import PurePosixPath


class EvidenceError(ValueError):
    pass


def _absolute(value):
    return isinstance(value,str) and value.startswith('/') and '\x00' not in value and '..' not in PurePosixPath(value).parts


def _number(value):
    return type(value) is int and 0 <= value < 2**32


def _ranges(value):
    if not isinstance(value,list) or not value or len(value)>4096:
        raise EvidenceError('subordinate ranges missing or invalid')
    pairs=[]
    for row in value:
        if (not isinstance(row,list) or len(row)!=2 or not _number(row[0]) or
                not _number(row[1]) or row[1]==0 or row[0]+row[1]>2**32):
            raise EvidenceError('subordinate ranges missing or invalid')
        pairs.append((row[0],row[1]))
    pairs.sort()
    for i in range(1,len(pairs)):
        if pairs[i][0] < pairs[i-1][0]+pairs[i-1][1]:
            raise EvidenceError('overlapping subordinate ranges')
    return pairs


def _validate(snapshot):
    keys={'login','uid','gid','home','shell','primary_group','supplementary_gids',
          'uid_owner_count','other_transition_name_absent','subuid','subgid','graph_root','filesystem_uuid','containers'}
    if not isinstance(snapshot,dict) or set(snapshot)!=keys:
        raise EvidenceError('snapshot fields missing or unsupported')
    if not isinstance(snapshot['login'],str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,31}',snapshot['login']):
        raise EvidenceError('invalid account name')
    if not _number(snapshot['uid']) or not _number(snapshot['gid']):
        raise EvidenceError('invalid UID or GID')
    if not all(_absolute(snapshot[k]) for k in ('home','shell','graph_root')):
        raise EvidenceError('invalid required path')
    if not isinstance(snapshot['primary_group'],str) or not snapshot['primary_group']:
        raise EvidenceError('invalid primary group')
    groups=snapshot['supplementary_gids']
    if not isinstance(groups,list) or not all(_number(g) for g in groups) or len(groups)!=len(set(groups)):
        raise EvidenceError('invalid supplementary groups')
    if type(snapshot['uid_owner_count']) is not int or snapshot['uid_owner_count']!=1:
        raise EvidenceError('UID ownership is ambiguous')
    if snapshot['other_transition_name_absent'] is not True:
        raise EvidenceError('other transition name is not confirmed absent')
    uuid=snapshot['filesystem_uuid']
    if not isinstance(uuid,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,127}',uuid):
        raise EvidenceError('invalid storage filesystem identity')
    containers=snapshot['containers']
    if (not isinstance(containers,dict) or not containers or len(containers)>4096 or
            not all(isinstance(k,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',k)
                    and isinstance(v,str) and re.fullmatch(r'[0-9a-f]{64}',v) for k,v in containers.items())):
        raise EvidenceError('container identities missing or invalid')
    return {'uid':snapshot['uid'],'gid':snapshot['gid'],'home':snapshot['home'],
            'shell':snapshot['shell'],'primary_group':snapshot['primary_group'],
            'supplementary_gids':sorted(groups),'subuid':_ranges(snapshot['subuid']),
            'subgid':_ranges(snapshot['subgid']),'graph_root':snapshot['graph_root'],
            'filesystem_uuid':uuid,'containers':containers}


def verify(before,after,old_name,new_name):
    """Return findings; supplied evidence is untrusted and never authorizes action."""
    try:
        if not isinstance(old_name,str) or not isinstance(new_name,str) or old_name==new_name:
            raise EvidenceError('invalid transition names')
        old=_validate(before); new=_validate(after)
        if before['login']!=old_name or after['login']!=new_name:
            raise EvidenceError('account name does not match transition')
    except (EvidenceError,TypeError,ValueError) as exc:
        return {'result':'blocked','reasons':['Invalid evidence: '+str(exc)],'authorizes_migration':False}
    labels={'uid':'UID','gid':'GID','home':'home path','shell':'login shell','primary_group':'primary group',
            'supplementary_gids':'supplementary groups','subuid':'subordinate UID ranges',
            'subgid':'subordinate GID ranges','graph_root':'Podman graph path',
            'filesystem_uuid':'storage filesystem identity','containers':'container identities'}
    changed=[label+' changed' for key,label in labels.items() if old[key]!=new[key]]
    return {'result':'blocked' if changed else 'matched','reasons':changed,
            'authorizes_migration':False,
            'limitation':'Snapshots are untrusted test evidence; a match cannot authorize a real migration.'}

"""Repair only the selected lamp's DHCP address; never issue control writes."""
from __future__ import annotations
import copy
import ctypes
import ipaddress
import json
import logging
import os
from pathlib import Path
import stat
import tempfile
_PRIVATE_NETWORKS=tuple(ipaddress.ip_network(value) for value in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))


def config_write_lock(path,timeout=2):
    from actions.jarvis_tuya_config_lock import config_write_lock as writer_lock
    return writer_lock(path,timeout=timeout)


def _private_address(value):
    try:
        address=ipaddress.ip_address(value)
        return str(address) if address.version==4 and any(address in network for network in _PRIVATE_NETWORKS) else None
    except (TypeError,ValueError):return None


def _identity(config):
    if not isinstance(config,dict) or not isinstance(config.get('auth'),dict):return None
    selected=config.get('selected_device',{})
    if not isinstance(selected,dict):return None
    return (config.get('auth',{}).get('terminal_id'),
            json.dumps({k:v for k,v in selected.items() if k!='ip'},sort_keys=True,separators=(',',':')))


def _allowed(check):
    try:return check() is True
    except Exception:return False


def discover_verified_address(config, lan, allowed, scanner=None):
    """Bounded discovery query, exact ID, then one authenticated status read.

    Supplying only this lamp to TinyTuya prevents loading another devices.json.
    poll=False forbids scanning/polling any other discovered device.
    """
    if not _allowed(allowed):return None
    selected=config['selected_device'];identifier=selected['id']
    # These versions authenticate the LAN session before returning status.
    # Older plaintext status protocols cannot prove ownership without a write.
    if float(selected.get('version',0)) not in {3.4,3.5}:return None
    if scanner is None:
        from tinytuya.scanner import devices
        scanner=devices
    logging.getLogger('tinytuya').setLevel(logging.CRITICAL)
    logging.getLogger('tinytuya.scanner').setLevel(logging.CRITICAL)
    found=scanner(verbose=False,scantime=8,color=False,poll=False,forcescan=False,
        byID=True,show_timer=False,discover=True,wantids=[identifier],
        tuyadevices=[{'id':identifier,'name':'selected lamp','key':selected['local_key']}]) or {}
    row=found.get(identifier) if isinstance(found,dict) else None
    if not isinstance(row,dict) or row.get('gwId')!=identifier:return None
    address=_private_address(row.get('ip'))
    if not address or address==selected.get('ip') or not _allowed(allowed):return None
    candidate=copy.deepcopy(config);candidate['selected_device']['ip']=address
    device=None
    try:
        driver=lan.TuyaLAN(candidate)
        device=driver._open()
        state=driver._read(device)
        switch=driver.point('switch_led',kind='bool');mode=driver.point('work_mode',kind='enum')
        switch.validate(state.get(switch.dp));mode.validate(state.get(mode.dp))
        return address if _allowed(allowed) else None
    except Exception:return None
    finally:
        if device is not None:
            try:device.close()
            except Exception:pass


def _copy_permissions(original, temporary):
    if os.name!='nt':
        os.chmod(temporary,stat.S_IMODE(original.stat().st_mode));return
    from ctypes import wintypes
    adv=ctypes.WinDLL('advapi32',use_last_error=True)
    adv.GetFileSecurityW.argtypes=(wintypes.LPCWSTR,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD))
    adv.GetSecurityDescriptorControl.argtypes=(ctypes.c_void_p,ctypes.POINTER(wintypes.WORD),ctypes.POINTER(wintypes.DWORD))
    adv.SetFileSecurityW.argtypes=(wintypes.LPCWSTR,wintypes.DWORD,ctypes.c_void_p)
    size=wintypes.DWORD()
    adv.GetFileSecurityW(str(original),4,None,0,ctypes.byref(size))
    if not size.value:raise ctypes.WinError(ctypes.get_last_error())
    descriptor=ctypes.create_string_buffer(size.value)
    if not adv.GetFileSecurityW(str(original),4,descriptor,size,ctypes.byref(size)):raise ctypes.WinError(ctypes.get_last_error())
    control,revision=wintypes.WORD(),wintypes.DWORD()
    if not adv.GetSecurityDescriptorControl(descriptor,ctypes.byref(control),ctypes.byref(revision)):raise ctypes.WinError(ctypes.get_last_error())
    flags=4|(0x80000000 if control.value&0x1000 else 0x20000000)
    if not adv.SetFileSecurityW(str(temporary),flags,descriptor):raise ctypes.WinError(ctypes.get_last_error())


def _replace_preserving_permissions(original, temporary):
    if os.name!='nt':os.replace(temporary,original);return
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.ReplaceFileW.argtypes=(wintypes.LPCWSTR,wintypes.LPCWSTR,wintypes.LPCWSTR,wintypes.DWORD,ctypes.c_void_p,ctypes.c_void_p)
    kernel.ReplaceFileW.restype=wintypes.BOOL
    # Flags 0: do not ignore ACL merge errors. Windows preserves the target ACL.
    if not kernel.ReplaceFileW(str(original),str(temporary),None,0,None,None):raise ctypes.WinError(ctypes.get_last_error())


def atomic_private_json(path, data, expected_bytes, allowed=lambda:True):
    """Atomic private writer primitive. Caller must already own config mutex."""
    path=Path(path);temporary=None;fd=None
    try:
        fd,name=tempfile.mkstemp(prefix='.tuya-address-',suffix='.tmp',dir=path.parent)
        temporary=Path(name)
        _copy_permissions(path,temporary)
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            fd=None;json.dump(data,stream,ensure_ascii=False,indent=2)
            stream.flush();os.fsync(stream.fileno())
        if not _allowed(allowed) or path.read_bytes()!=expected_bytes:return False
        _replace_preserving_permissions(path,temporary)
        return True
    finally:
        if fd is not None:os.close(fd)
        if temporary is not None:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass


def persist_verified_address(path, expected, address, allowed):
    """Compare ownership and previous IP, merge only IP, atomically persist.

    The file is rechecked after fsync to avoid overwriting a concurrent setup
    or token refresh. A canceled owner cannot commit or revive a music session.
    """
    address=_private_address(address)
    if not address or _identity(expected) is None or address==expected.get('selected_device',{}).get('ip'):return False
    path=Path(path)
    try:
        # This commit runs on the background worker while the music owner lock
        # is held; fail quickly rather than block a fresh colour frame.
        with config_write_lock(path,timeout=.05):
            if not _allowed(allowed):return False
            before=path.read_bytes()
            if len(before)>2_000_000:return False
            current=json.loads(before.decode('utf-8-sig'))
            if _identity(current)!=_identity(expected):return False
            old=current['selected_device'].get('ip')
            if old==address:return _allowed(allowed)
            if old!=expected['selected_device'].get('ip'):return False
            current['selected_device']['ip']=address
            return atomic_private_json(path,current,before,allowed)
    except (OSError,ValueError,TypeError,KeyError):return False

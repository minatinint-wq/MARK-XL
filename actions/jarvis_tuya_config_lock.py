"""Bounded cooperative private-config writer lock, shared by all profiles."""
from contextlib import contextmanager
import ctypes
import hashlib
import os
from pathlib import Path
import sys
import threading
from time import monotonic, sleep
import types

_created=types.ModuleType('_jarvis_tuya_config_lock_state')
_created.gate=threading.Lock();_created.locks={};_created.local=threading.local()
_state=sys.modules.setdefault('_jarvis_tuya_config_lock_state',_created)


@contextmanager
def config_write_lock(path, timeout=2.0):
    """No network work belongs inside this lock; recursive aliases share depth."""
    identity=os.path.normcase(str(Path(path).resolve()))
    key=hashlib.sha256(identity.encode('utf-8')).hexdigest()
    with _state.gate:local_lock=_state.locks.setdefault(key,threading.RLock())
    deadline=monotonic()+max(0,float(timeout))
    if not local_lock.acquire(timeout=max(0,deadline-monotonic())):raise TimeoutError('Configuração ocupada.')
    depths=getattr(_state.local,'depths',None)
    if depths is None:depths={};_state.local.depths=depths
    handle=None;stream=None;acquired=False
    try:
        if depths.get(key,0):
            depths[key]+=1
            try:yield
            finally:depths[key]-=1
            return
        if os.name=='nt':
            from ctypes import wintypes
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.CreateMutexW.argtypes=(ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR);kernel.CreateMutexW.restype=wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes=(wintypes.HANDLE,wintypes.DWORD);kernel.WaitForSingleObject.restype=wintypes.DWORD
            kernel.ReleaseMutex.argtypes=(wintypes.HANDLE,);kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
            handle=kernel.CreateMutexW(None,False,'Local\\JarvisTuyaConfig-'+key)
            if not handle:raise ctypes.WinError(ctypes.get_last_error())
            result=kernel.WaitForSingleObject(handle,max(0,int((deadline-monotonic())*1000)))
            if result not in {0,0x80}:raise TimeoutError('Configuração ocupada.')
            acquired=True
        else:
            import fcntl
            lock_path=Path(path).resolve().with_name('.tuya-config-'+key+'.lock')
            lock_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            descriptor=os.open(lock_path,os.O_CREAT|os.O_RDWR,0o600);stream=os.fdopen(descriptor,'a+b')
            while True:
                try:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB);acquired=True;break
                except BlockingIOError:
                    if monotonic()>=deadline:raise TimeoutError('Configuração ocupada.')
                    sleep(min(.01,max(0,deadline-monotonic())))
        depths[key]=1
        try:yield
        finally:depths.pop(key,None)
    finally:
        if handle:
            if acquired:kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        if stream is not None:
            if acquired:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
            stream.close()
        local_lock.release()

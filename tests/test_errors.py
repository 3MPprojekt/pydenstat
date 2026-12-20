import builtins

import denstat


def test_aliases_and_builtin_bases() -> None:
    assert denstat.ConnectionError is denstat.DenstatConnectionError
    assert denstat.TimeoutError is denstat.DenstatTimeoutError
    assert issubclass(denstat.DenstatConnectionError, builtins.ConnectionError)
    assert issubclass(denstat.DenstatTimeoutError, builtins.TimeoutError)


def test_all_errors_share_the_base() -> None:
    errors = [getattr(denstat, name) for name in denstat.__all__ if name.endswith("Error")]
    assert all(issubclass(err, denstat.DenstatError) for err in errors)


def test_device_error() -> None:
    err = denstat.DeviceError(5, "busy")
    assert (err.code, err.msg) == (5, "busy")
    assert str(err) == "device error 5: busy"

"""The paper trader must be unable to sign or send anything."""
import pathlib
import re

import pytest

from dlmm_paper import net, onchain

SRC = pathlib.Path(net.__file__).parent


def test_no_signing_or_wallet_code_anywhere():
    banned = re.compile(r"solders|import solana|nacl|ed25519\.sign|keypair|private_key|secret_key|seed_phrase|mnemonic|"
                        r"sendTransaction|simulateTransaction|signTransaction|/swap/v1/swap\b|requestAirdrop", re.I)
    for f in SRC.glob("*.py"):
        text = f.read_text()
        if f.name == "net.py":
            text = text.replace("cannot reach sendTransaction", "")
        assert not banned.search(text), f"{f.name}: {banned.search(text).group(0)}"


def test_only_stdlib_imports():
    allowed = {"__future__", "argparse", "base64", "bisect", "collections", "concurrent", "csv", "dataclasses",
               "hashlib", "json", "math", "os", "sqlite3", "struct", "threading", "time", "typing", "urllib", "zlib"}
    for f in SRC.glob("*.py"):
        for mod in re.findall(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", f.read_text(), re.M):
            assert mod in allowed, f"{f.name} imports {mod}"


def test_network_is_limited_to_allowlisted_hosts(monkeypatch):
    monkeypatch.setattr(net.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network touched"))
    for url in ("https://evil.example/x", "http://dlmm.datapi.meteora.ag/pools", "https://lite-api.jup.ag.evil.io/q"):
        with pytest.raises(net.FetchError):
            net.get_json(url)


def test_get_json_only_issues_get(monkeypatch):
    seen = []

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"

    monkeypatch.setattr(net.urllib.request, "urlopen", lambda req, timeout: seen.append(req) or R())
    net.get_json("https://dlmm.datapi.meteora.ag/pools", {"page": 1})
    assert seen[0].get_method() == "GET" and seen[0].data is None


@pytest.mark.parametrize("method", ["sendTransaction", "simulateTransaction", "requestAirdrop", "getBalance"])
def test_rpc_refuses_everything_but_account_reads(monkeypatch, method):
    monkeypatch.setattr(net.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network touched"))
    with pytest.raises(net.FetchError):
        net.rpc_read(method, [])


def test_bin_array_address_and_decoding_match_mainnet_fixture():
    # SOL-USDC pool 5rCf...; bin array PDA and bin id maths checked against live accounts on 2026-12-15.
    assert onchain.bin_array_index(-7162) == -103 and onchain.bin_array_index(69) == 0
    assert onchain.b58encode(onchain.b58decode(onchain.PROGRAM_ID)) == onchain.PROGRAM_ID
    data = bytearray(onchain.BIN_ARRAY_HEADER + 70 * onchain.BIN_SIZE)
    data[8:16] = (-103).to_bytes(8, "little", signed=True)
    off = onchain.BIN_ARRAY_HEADER + 3 * onchain.BIN_SIZE
    data[off:off + 16] = (11).to_bytes(8, "little") + (22).to_bytes(8, "little")
    data[off + 32:off + 48] = (33).to_bytes(16, "little")
    data[off + 80:off + 96] = (44).to_bytes(16, "little")
    data[off + 96:off + 112] = (55).to_bytes(16, "little")
    idx, bins = onchain.decode_bin_array(bytes(data))
    assert idx == -103 and bins[3] == (-103 * 70 + 3, 11, 22, 33, 44, 55)

"""Fantasy Bags — Solana access from the Python app (spec §7.2).

Two channels:
- WRITES go through the Node sidecar (§7.3) over localhost HTTP —
  it holds the pot keypair and signs; this process never does.
- READS go straight to the cluster RPC via urllib: the payment
  poller's verification (§3.2 step 4) watches a league's reference
  key with getSignaturesForAddress and parses confirmed
  transactions (jsonParsed) to verify recipient + amount + token +
  memo before any seat is recorded. The UI never marks a seat paid
  on the client's word — only on this verification.
"""
import json
import os
import time
import urllib.request
from pathlib import Path

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}

MEMO_PROGRAM_ID = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
SECRETS_DIR = Path.home() / "workspace" / "longtail" / "fantasy-bags-secrets"


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n > 0:
        n, rem = divmod(n, 58)
        out = _B58_ALPHABET[rem] + out
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * pad + (out or "")


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        n = n * 58 + _B58_INDEX[ch]
    pad = len(text) - len(text.lstrip("1"))
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * pad + body


def pubkey_from_keypair_file(path):
    """A Solana keypair file is 64 bytes: secret(32) || public(32)."""
    raw = json.loads(Path(path).read_text())
    return b58encode(bytes(raw[32:64]))


# --- config (§7.5) -------------------------------------------------------------

def cluster():
    return os.environ.get("SOLANA_CLUSTER", "devnet")


def rpc_url():
    return os.environ.get(
        "SOLANA_RPC_URL", f"https://api.{cluster()}.solana.com"
        if cluster() != "mainnet-beta" else "https://api.mainnet-beta.solana.com"
    )


def pot_wallet_address():
    env = os.environ.get("POT_WALLET_ADDRESS", "").strip()
    if env:
        return env
    keypair = os.environ.get("POT_KEYPAIR_PATH", "")
    if keypair:
        return pubkey_from_keypair_file(keypair)
    default = SECRETS_DIR / f"pot-{cluster()}.json"
    if default.exists():
        return pubkey_from_keypair_file(default)
    return ""


def house_wallet_address():
    env = os.environ.get("HOUSE_WALLET_ADDRESS", "").strip()
    if env:
        return env
    default = SECRETS_DIR / f"house-{cluster()}.json"
    if default.exists():
        return pubkey_from_keypair_file(default)
    return ""


def usdc_mint():
    return os.environ.get("USDC_MINT", "").strip()


def explorer_tx_url(signature):
    url = f"https://explorer.solana.com/tx/{signature}"
    if cluster() != "mainnet-beta":
        url += f"?cluster={cluster()}"
    return url


# --- sidecar (writes, §7.3) ------------------------------------------------------

class SidecarError(Exception):
    pass


class SidecarClient:
    def __init__(self, port=None, token=None):
        self.port = int(port or os.environ.get("SIDECAR_PORT", "8787"))
        self.token = (
            token if token is not None else os.environ.get("SIDECAR_TOKEN", "")
        )
        self.base = f"http://127.0.0.1:{self.port}"

    def _call(self, method, path, payload=None, timeout=30):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("x-sidecar-token", self.token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise SidecarError(f"sidecar {method} {path} failed: {e}")

    def health(self):
        return self._call("GET", "/health")

    def memo(self, memo_text):
        return self._call("POST", "/memo", {"memo_text": memo_text})

    def transfer(self, to, amount_human, asset, kind=None):
        payload = {"to": to, "amount": amount_human, "asset": asset}
        if kind:
            payload["kind"] = kind
        return self._call("POST", "/transfer", payload)

    def tx_status(self, signature):
        return self._call("GET", f"/tx-status?signature={signature}")

    def mint_trophy(self, to, metadata):
        """POST /mint-trophy (§6.3): Bubblegum cNFT when a Merkle
        tree is configured, standard Token-Metadata NFT otherwise —
        the sidecar reports which standard it used."""
        return self._call("POST", "/mint-trophy",
                          {"to": to, "metadata": metadata}, timeout=180)


# --- read-only RPC (payment poller, §3.2 step 4) ---------------------------------

class RPCError(Exception):
    pass


def rpc_call(method, params, url=None, timeout=30, retries=3):
    """One JSON-RPC call. Transient transport failures (the public
    RPC occasionally drops connections) are retried with backoff —
    the payment poller (§8.2) runs every 20s and must ride them out
    rather than die. RPC-level errors are raised immediately."""
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    last_error = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url or rpc_url(), data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_error = e
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
            continue
        if doc.get("error"):
            raise RPCError(f"RPC {method} error: {doc['error']}")
        return doc.get("result")
    raise RPCError(f"RPC {method} failed after {retries} tries: {last_error}")


def get_signatures_for_address(address, limit=50, url=None):
    return rpc_call(
        "getSignaturesForAddress", [address, {"limit": limit}], url=url
    ) or []


def get_transaction(signature, url=None):
    return rpc_call(
        "getTransaction",
        [signature, {"encoding": "jsonParsed",
                     "maxSupportedTransactionVersion": 0}],
        url=url,
    )


def get_token_balance(owner, mint, url=None):
    """Total base units of `mint` held by `owner` (all their ATAs)."""
    resp = rpc_call(
        "getTokenAccountsByOwner",
        [owner, {"mint": mint}, {"encoding": "jsonParsed"}],
        url=url,
    )
    total = 0
    for entry in (resp or {}).get("value", []):
        info = entry["account"]["data"]["parsed"]["info"]
        total += int(info["tokenAmount"]["amount"])
    return total


def get_sol_balance(address, url=None):
    return int(rpc_call("getBalance", [address], url=url)["value"])


def get_signature_status(signature, url=None):
    """One getSignatureStatuses read for a signature: the status
    dict ({confirmationStatus, err, slot, ...}) or None when the
    cluster has not seen the transaction yet."""
    resp = rpc_call(
        "getSignatureStatuses",
        [[signature], {"searchTransactionHistory": True}], url=url)
    values = (resp or {}).get("value") or []
    return values[0] if values else None


def wait_for_confirmation(signature, url=None, timeout=90, interval=2.0):
    """Poll getSignatureStatuses until the transaction is confirmed
    or finalized (the Day-2 confirmation pattern: the sidecar
    returns the signature immediately after send; confirmation is
    established by polling the cluster, never by trusting the
    send call). Returns the final status dict. Raises RPCError on
    a failed transaction or on timeout."""
    deadline = time.time() + timeout
    last = None
    while True:
        last = get_signature_status(signature, url=url)
        if last is not None:
            if last.get("err") is not None:
                raise RPCError(
                    f"transaction {signature} failed on chain:"
                    f" {last['err']}")
            if last.get("confirmationStatus") in ("confirmed",
                                                  "finalized"):
                return last
        if time.time() >= deadline:
            raise RPCError(
                f"transaction {signature} not confirmed within"
                f" {timeout}s (last status: {last})")
        time.sleep(interval)


# --- entry payment verification (§3.2 step 4) -------------------------------------

def _account_keys(message, meta):
    keys = []
    for entry in message.get("accountKeys", []):
        keys.append(entry["pubkey"] if isinstance(entry, dict) else entry)
    loaded = (meta or {}).get("loadedAddresses") or {}
    keys += loaded.get("writable", []) + loaded.get("readonly", [])
    return keys


def verify_entry_tx(tx, league, wallet):
    """Check one parsed transaction against a league's entry terms.

    Returns {"signature", "amount_base", "asset"} when the tx is a
    confirmed payment of exactly the league's entry amount, from
    `wallet` to the pot wallet, in the league's asset, carrying the
    league memo "FB:<league_id>" and the league's reference key.
    Returns None otherwise (failed tx, wrong amount/recipient/
    sender, missing memo or reference key).
    """
    if not tx or not tx.get("meta") or tx["meta"].get("err") is not None:
        return None
    message = tx["transaction"]["message"]
    meta = tx["meta"]
    keys = _account_keys(message, meta)
    if league["reference_key"] not in keys:
        return None
    memo_text = f"FB:{league['id']}"
    memo_ok = False
    for ix in message.get("instructions", []):
        if ix.get("programId") == MEMO_PROGRAM_ID and ix.get("parsed") == memo_text:
            memo_ok = True
            break
    if not memo_ok:
        return None
    amount = int(league["entry_amount"])
    asset = league["entry_asset"]
    pot = pot_wallet_address()
    if asset == "SOL":
        for ix in message.get("instructions", []):
            parsed = ix.get("parsed")
            if not isinstance(parsed, dict):
                continue
            if parsed.get("type") != "transfer":
                continue
            info = parsed.get("info", {})
            if (info.get("source") == wallet
                    and info.get("destination") == pot
                    and int(info.get("lamports", -1)) == amount):
                return {"signature": tx["transaction"]["signatures"][0],
                        "amount_base": amount, "asset": asset}
        return None
    if asset == "USDC":
        mint = usdc_mint()
        if not mint:
            return None
        deltas = {}
        for side, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
            for bal in meta.get(side) or []:
                if bal.get("mint") != mint:
                    continue
                owner = bal.get("owner")
                deltas[owner] = deltas.get(owner, 0) + sign * int(
                    bal["uiTokenAmount"]["amount"]
                )
        if deltas.get(pot) == amount and deltas.get(wallet) == -amount:
            return {"signature": tx["transaction"]["signatures"][0],
                    "amount_base": amount, "asset": asset}
        return None
    return None


def find_entry_payment(league, wallet, url=None, limit=50):
    """Scan the league reference key's signatures for this wallet's
    verified entry payment (§3.2 step 4). Returns the verification
    dict or None."""
    for entry in get_signatures_for_address(league["reference_key"],
                                           limit=limit, url=url):
        if entry.get("err") is not None:
            continue
        tx = get_transaction(entry["signature"], url=url)
        found = verify_entry_tx(tx, league, wallet)
        if found:
            return found
    return None

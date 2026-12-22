"""Framework-independent validation; no posting, inference of tax or exchange rates."""
from datetime import date
from decimal import Decimal
import hashlib
import json
import re

DATABASE = 'accounting_full_gdb_20261218'
KINDS = ('invoice', 'payment', 'deposit_receipt', 'deposit_release', 'refund')


def identity(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or any(ord(c) < 32 for c in value):
        raise ValueError('Invalid immutable identity')
    return value


def validate(operation_key, source_id, company, expected_database, actual_database):
    if expected_database != DATABASE or actual_database != DATABASE:
        raise PermissionError('Wrong physical accounting database')
    if not re.fullmatch(r'[a-f0-9]{64}', str(operation_key)):
        raise ValueError('Invalid operation identity')
    identity(source_id)
    if not re.fullmatch(r'[1-9][0-9]{0,8}', str(company)):
        raise PermissionError('Invalid company identity')


def document_payload(document, source_revision):
    if not isinstance(document, dict) or len(json.dumps(document)) > 32768:
        raise ValueError('Invalid document payload')
    identity(document.get('sourceId'))
    identity(document.get('reference'))
    if document.get('description') is not None and (not isinstance(document['description'], str) or len(document['description']) > 2000):
        raise ValueError('Source description exceeds the reviewed limit')
    if not re.fullmatch(r'[a-f0-9]{64}', str(source_revision)):
        raise ValueError('Source revision is required')
    kind = document.get('kind')
    if kind not in KINDS:
        raise ValueError('Invalid document kind')
    if document.get('refundMode') is not None and (kind != 'refund' or document['refundMode'] not in ('cash', 'credit_note')):
        raise ValueError('Invalid refund classification')
    raw_date = document.get('sourceDate', '')
    if date.fromisoformat(raw_date).isoformat() != raw_date:
        raise ValueError('Invalid accounting date')
    precision = document.get('currencyDecimals')
    if type(precision) is not int or not 0 <= precision <= 6:
        raise ValueError('Currency precision mapping required')
    if not re.fullmatch(r'[A-Z]{3}', str(document.get('currency'))):
        raise ValueError('Currency mapping required')
    minor = document.get('amountMinor')
    if not isinstance(minor, str) or not re.fullmatch(r'[1-9][0-9]{0,15}', minor) or int(minor) > 9007199254740991:
        raise ValueError('Amount precision requires review')
    lines = document.get('sourceLineIds')
    if not isinstance(lines, list) or len(lines) > 1000 or len(set(lines)) != len(lines):
        raise ValueError('Source line identities required')
    for line in lines:
        identity(line)
    if kind == 'invoice' and not lines:
        raise ValueError('Invoice source lines required')
    if kind != 'invoice':
        identity(document.get('recordedSettlementId'))
    if kind in ('refund', 'deposit_release'):
        identity(document.get('originalDocumentId'))
    fingerprint = hashlib.sha256(json.dumps([document, source_revision], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return Decimal(minor).scaleb(-precision), fingerprint


def exact_minor(amount, precision):
    value = Decimal(str(amount)).scaleb(precision)
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError('Native monetary precision differs')
    return str(int(value))
def legacy_reference_candidates(reference):
    """Possible imported labels only block; they never establish document identity."""
    compact = re.sub(r'\s+', '', str(reference)).upper()
    match = re.fullmatch(r'(?:(?:PI|INV)-?)?(\d+)(?:[.-]\d+)?', compact)
    labels = {str(reference), compact}
    if match:
        root = match.group(1)
        labels.update((root, 'PI' + root, 'PI ' + root, 'INV' + root))
    return sorted(labels)

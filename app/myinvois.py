from dataclasses import dataclass

from pydantic import TypeAdapter

from .models import Account


ACCOUNT = TypeAdapter(Account)


def one(nodes):
    if not isinstance(nodes, list) or len(nodes) != 1 or not isinstance(nodes[0], dict):
        raise ValueError("Expected one UBL element")
    return nodes[0]


def scalar(parent, name):
    value = one(parent[name])["_"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a UBL string")
    return value


@dataclass(frozen=True)
class InvoiceEvidence:
    document_id: str
    supplier_id: str | None = None
    buyer_id: str | None = None
    account: str | None = None
    bank_id: str | None = None
    evidence_status: str = "INVALID"
    source: str = "SIMULATED"
    validation_status: str = "SIMULATED"


def parse_invoice(payload, *, invoice_id, supplier_id, buyer_id, verified_account):
    """Read the sample's UBL JSON structure and associate it before comparing."""
    document_id = invoice_id
    supplier = buyer = None
    try:
        invoice = one(payload["Invoice"])
        document_id = scalar(invoice, "ID")
        supplier = party_id(invoice, "AccountingSupplierParty")
        buyer = party_id(invoice, "AccountingCustomerParty")
        if (document_id, supplier, buyer) != (invoice_id, supplier_id, buyer_id):
            return InvoiceEvidence(document_id, supplier, buyer)
        payment = one(invoice["PaymentMeans"]) if "PaymentMeans" in invoice else {}
        payee = one(payment["PayeeFinancialAccount"]) if "PayeeFinancialAccount" in payment else {}
        if "ID" not in payee:
            return InvoiceEvidence(document_id, supplier, buyer, evidence_status="UNAVAILABLE")
        account = ACCOUNT.validate_python(scalar(payee, "ID"), strict=True)
    except (KeyError, TypeError, ValueError):
        return InvoiceEvidence(document_id, supplier, buyer)
    status = "MATCH" if account == verified_account else "CONFLICT"
    return InvoiceEvidence(document_id, supplier, buyer, account, evidence_status=status)


def party_id(invoice, key):
    party = one(one(invoice[key])["Party"])
    identifiers = party["PartyIdentification"]
    if not isinstance(identifiers, list):
        raise ValueError("Expected UBL party identifiers")
    tins = [item for item in identifiers if one(item["ID"]).get("schemeID") == "TIN"]
    return scalar(one(tins), "ID")


def simulated_invoice(invoice_id, supplier_id, buyer_id, account=None):
    def party(identifier):
        return [{"Party": [{"PartyIdentification": [{"ID": [{"_": identifier, "schemeID": "TIN"}]}]}]}]

    invoice = {
        "ID": [{"_": invoice_id}],
        "InvoiceTypeCode": [{"_": "01", "listVersionID": "1.1"}],
        "AccountingSupplierParty": party(supplier_id),
        "AccountingCustomerParty": party(buyer_id),
    }
    if account is not None:
        invoice["PaymentMeans"] = [{"PaymentMeansCode": [{"_": "03"}],
                                    "PayeeFinancialAccount": [{"ID": [{"_": account}]}]}]
    return {"Invoice": [invoice]}

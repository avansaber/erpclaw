"""The purchases plugin's own declarations: the area for purchase orders with its place, the number series of
the order cycle, its voucher types, the supplier credit as a source of what a supplier is owed, and the documents
that may carry files."""
from erpclaw_core.declarations import AreaDecl, OwedSource

DECLARES = {
    "areas": [AreaDecl(key="purchase_orders",
                       words="Purchase orders, receipts, returns and what suppliers still owe.", place=65)],
    "series": ["PO", "PRN", "RTN", "PCN"],
    "voucher_types": ["purchase_receipt", "purchase_return", "supplier_credit"],
    "owed_sources": [OwedSource("supplier_credit", "payable", item=False)],
    "attachment_types": ["purchase_order", "purchase_receipt", "supplier_bill", "supplier_credit"],
}

"""Manufacturing planning does not count goods in a quarantine bin."""
from test_planning_demand import quantities, sale, shop  # noqa: F401
from work_order_books import MAIN


def test_goods_in_quarantine_are_planned_again(shop):  # noqa: F811
    shop.received("Widget", "8", "1")
    shop.play("add_bin", warehouse=MAIN, code="Q-01", kind="quarantine")
    sale(shop)

    def planned():
        return shop.read("list_planned_work_orders")["data"]

    assert quantities(planned(), "planned") == {"Widget": "2", "Sub": "4"}
    shop.play("move_between_bins", warehouse=MAIN, item="Widget", quantity="5", to_bin="Q-01")
    result = planned()
    assert quantities(result, "planned") == {"Widget": "7", "Sub": "14"}

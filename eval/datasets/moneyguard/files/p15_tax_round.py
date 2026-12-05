GST_RATE = 0.18


def invoice_lines(items: list[dict]) -> dict:
    subtotal = sum(item["unit_price"] * item["qty"] for item in items)
    gst = round(subtotal * GST_RATE, 2)
    return {"subtotal": subtotal, "gst": gst, "grand_total": subtotal + gst}

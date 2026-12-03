def item_for_widget(widget, property_name, items):
    """Find the owning list item for a row or any of its child controls."""
    while widget is not None:
        item = items.get(widget.property(property_name))
        if item is not None:
            return item
        widget = widget.parentWidget()
    return None

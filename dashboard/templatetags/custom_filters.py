from django import template

register = template.Library()

@register.filter
def get_item(dictionary, key):
    """
    Template filter to get item from dictionary by key.
    Usage: {{ my_dict|get_item:"key_name" }}
    """
    if dictionary is None:
        return None
    return dictionary.get(key)

@register.filter
def mul(value, arg):
    """
    Multiply the value by the arg.
    Usage: {{ value|mul:3 }}
    """
    try:
        return int(value) * int(arg)
    except (ValueError, TypeError):
        return ''

@register.filter
def mulf(value, arg):
    """
    Multiply preserving floats (unlike `mul`, which truncates to int).
    Usage: {{ fraction|mulf:100 }}  -> e.g. 0.95 -> 95.0
    """
    try:
        return float(value) * float(arg)
    except (ValueError, TypeError):
        return ''

@register.filter(name='add')
def add_filter(value, arg):
    """
    Add the arg to the value.
    Usage: {{ value|add:3 }}
    """
    try:
        return int(value) + int(arg)
    except (ValueError, TypeError):
        try:
            return value + arg
        except:
            return ''


@register.filter
def metric_label(value):
    if value is None:
        return ''
    raw = str(value)
    mapping = {
        'latest_trade_out': 'Latest Trade Out',
        'new_leases_total': 'New Leases Total',
        'renewal_total': 'Renewal Total',
        'availability_as_of': 'Availability As Of',
        'average_occupancy': 'Average Occupancy',
        'beds_baths': 'Beds / Baths',
    }
    if raw in mapping:
        return mapping[raw]
    return raw.replace('_', ' ').title()

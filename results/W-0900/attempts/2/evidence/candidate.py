def stock_left(moves, item):
    left = 0
    for move in moves:
        if move['item'] == item:
            if move['kind'] == 'in':
                left += move['count']
            else:
                left -= move['count']
    return left

def low_items(moves, at_most):
    names = {move['item'] for move in moves}
    return sorted([name for name in names if stock_left(moves, name) <= at_most])

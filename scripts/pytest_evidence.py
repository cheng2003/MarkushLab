"""Keep pytest node IDs with their execution results in JUnit reports."""


def pytest_collection_modifyitems(items):
    for item in items:
        item.user_properties.append(("markush_nodeid", item.nodeid))

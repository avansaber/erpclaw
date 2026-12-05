"""The warehouse plugin's manifest declarations: the area it owns."""
from erpclaw_core.declarations import AreaDecl

DECLARES = {
    "areas": [AreaDecl(key="warehouse", words="pick lists and packages in a warehouse", place=76)],
}

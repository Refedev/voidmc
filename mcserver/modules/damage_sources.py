"""Authoritative identity validation shared by optional damage providers."""
def valid_damage_source(source,server,instance):
    if source.instance is not instance:return False
    owner=getattr(source,'_owner',None)
    if owner is not None:
        return owner.server is server and owner.contains(source) and not getattr(source,'dead',False)
    connection=getattr(source,'connection',None)
    if connection is not None:
        return connection.server is server and not connection.closing
    # Compatibility for application-owned sources supported by living entities.
    return bool(getattr(source,'can_interact',False))

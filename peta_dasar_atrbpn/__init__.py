def classFactory(iface):
    from .plugin import PetaDasarPlugin
    return PetaDasarPlugin(iface)

from rest_framework import permissions, viewsets

from apps.accounts.scoping import EmpresaScopedQuerysetMixin

from .models import Deposito, Empresa, PuntoVenta, Sucursal
from .serializers import (
    DepositoSerializer,
    EmpresaSerializer,
    PuntoVentaSerializer,
    SucursalSerializer,
)


class EmpresaViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Empresa.objects.select_related("moneda_default").all()
    serializer_class = EmpresaSerializer
    permission_classes = [permissions.IsAuthenticated]


class SucursalViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Sucursal.objects.select_related("empresa").prefetch_related("depositos", "puntos_venta")
    serializer_class = SucursalSerializer
    permission_classes = [permissions.IsAuthenticated]


class DepositoViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Deposito.objects.select_related("sucursal", "sucursal__empresa")
    serializer_class = DepositoSerializer
    permission_classes = [permissions.IsAuthenticated]


class PuntoVentaViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = PuntoVenta.objects.select_related("sucursal", "sucursal__empresa")
    serializer_class = PuntoVentaSerializer
    permission_classes = [permissions.IsAuthenticated]

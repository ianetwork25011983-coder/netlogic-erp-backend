from rest_framework import permissions, viewsets

from apps.accounts.scoping import EmpresaScopedQuerysetMixin

from .models import Cupon, ListaPrecio, Promocion
from .serializers import CuponSerializer, ListaPrecioSerializer, PromocionSerializer


class ListaPrecioViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = ListaPrecio.objects.select_related("empresa", "moneda").prefetch_related("precios")
    serializer_class = ListaPrecioSerializer
    permission_classes = [permissions.IsAuthenticated]


class PromocionViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Promocion.objects.select_related("empresa", "categoria").prefetch_related("productos")
    serializer_class = PromocionSerializer
    permission_classes = [permissions.IsAuthenticated]


class CuponViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Cupon.objects.select_related("empresa")
    serializer_class = CuponSerializer
    permission_classes = [permissions.IsAuthenticated]

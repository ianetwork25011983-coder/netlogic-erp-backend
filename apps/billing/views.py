from rest_framework import permissions, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.scoping import (
    EmpresaScopedQuerysetMixin,
    get_scoped_object,
    get_scoped_object_or_none,
)
from apps.companies.models import Deposito, Empresa, PuntoVenta, Sucursal
from apps.customers.models import Cliente

from .models import DocumentoVenta
from .serializers import (
    AnularDocumentoInputSerializer,
    ConvertirPresupuestoInputSerializer,
    DocumentoVentaSerializer,
    EmitirDocumentoInputSerializer,
)
from .services import BillingError, BillingService


class DocumentoVentaViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    """Lectura: los documentos se crean exclusivamente vía BillingService.emitir_documento()."""

    queryset = DocumentoVenta.objects.select_related(
        "empresa", "sucursal", "punto_venta", "cliente", "moneda", "deposito_salida", "usuario", "documento_referencia",
    ).prefetch_related("items")
    serializer_class = DocumentoVentaSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["tipo_documento", "estado", "cliente", "condicion_venta"]


class EmitirDocumentoVentaView(APIView):
    """POST /api/billing/documentos/emitir/ -- emite Factura/NC/ND/Presupuesto/Remisión."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = EmitirDocumentoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = request.user
        empresa = get_scoped_object(Empresa, user, data["empresa"])
        # Sucursal, punto de venta y depósito se resuelven DENTRO de la empresa
        # elegida, no solo dentro del tenant: emitir con el punto de venta de
        # otra sucursal rompería la correlatividad del timbrado.
        sucursal = get_scoped_object(Sucursal, user, data["sucursal"], empresa=empresa)
        punto_venta = get_scoped_object(PuntoVenta, user, data["punto_venta"], sucursal=sucursal)
        cliente = get_scoped_object(Cliente, user, data["cliente"], empresa=empresa)
        deposito_salida = get_scoped_object_or_none(
            Deposito, user, data.get("deposito_salida"), sucursal__empresa=empresa
        )
        documento_referencia = get_scoped_object_or_none(
            DocumentoVenta, user, data.get("documento_referencia"), empresa=empresa
        )

        try:
            documento = BillingService.emitir_documento(
                empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                tipo_documento=data["tipo_documento"], cliente=cliente, moneda_code=data["moneda_code"],
                items_data=data["items"], usuario=request.user, condicion_venta=data["condicion_venta"],
                fecha_emision=data.get("fecha_emision"), fecha_vencimiento=data.get("fecha_vencimiento"),
                documento_referencia=documento_referencia, afecta_inventario=data["afecta_inventario"],
                deposito_salida=deposito_salida, observaciones=data.get("observaciones", ""),
            )
        except BillingError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(DocumentoVentaSerializer(documento).data, status=status.HTTP_201_CREATED)


class AnularDocumentoVentaView(APIView):
    """POST /api/billing/documentos/<id>/anular/ {"motivo": "..."}"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, documento_id):
        serializer = AnularDocumentoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        documento = get_scoped_object(DocumentoVenta, request.user, documento_id)

        try:
            documento = BillingService.anular_documento(documento, serializer.validated_data["motivo"], request.user)
        except BillingError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(DocumentoVentaSerializer(documento).data)


class ConvertirPresupuestoView(APIView):
    """POST /api/billing/documentos/<id>/convertir-a-factura/"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, documento_id):
        serializer = ConvertirPresupuestoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = request.user
        presupuesto = get_scoped_object(DocumentoVenta, user, documento_id)
        punto_venta = get_scoped_object(
            PuntoVenta, user, data["punto_venta"], sucursal__empresa=presupuesto.empresa
        )
        deposito_salida = get_scoped_object_or_none(
            Deposito, user, data.get("deposito_salida"), sucursal__empresa=presupuesto.empresa
        )

        try:
            factura = BillingService.convertir_presupuesto_a_factura(
                presupuesto, punto_venta=punto_venta, usuario=request.user,
                afecta_inventario=data["afecta_inventario"], deposito_salida=deposito_salida,
                condicion_venta=data["condicion_venta"],
            )
        except BillingError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(DocumentoVentaSerializer(factura).data, status=status.HTTP_201_CREATED)


class DesgloseImpuestosView(APIView):
    """GET /api/billing/documentos/<id>/desglose-impuestos/"""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, documento_id):
        documento = get_scoped_object(DocumentoVenta, request.user, documento_id)
        return Response(documento.desglose_impuestos())

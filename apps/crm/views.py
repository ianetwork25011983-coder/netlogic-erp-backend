from rest_framework import permissions, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.scoping import EmpresaScopedQuerysetMixin, get_scoped_object

from .models import Contacto, EtapaPipeline, Interaccion, Oportunidad, Prospecto
from .serializers import (
    ContactoSerializer,
    ConvertirProspectoInputSerializer,
    EtapaPipelineSerializer,
    InteraccionSerializer,
    MoverEtapaInputSerializer,
    OportunidadSerializer,
    ProspectoSerializer,
)
from .services import CRMError, CRMService


class ProspectoViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Prospecto.objects.select_related("empresa", "responsable", "cliente_convertido").prefetch_related("contactos")
    serializer_class = ProspectoSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["estado", "responsable"]


class ConvertirProspectoView(APIView):
    """POST /api/crm/prospectos/<id>/convertir/"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, prospecto_id):
        serializer = ConvertirProspectoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        prospecto = get_scoped_object(Prospecto, request.user, prospecto_id)

        from apps.currencies.models import Currency

        moneda = get_scoped_object(Currency, request.user, data["moneda_default_id"])

        try:
            cliente = CRMService.convertir_prospecto_a_cliente(
                prospecto, ruc=data["ruc"], moneda_default=moneda, tipo_contribuyente=data["tipo_contribuyente"],
                dias_credito=data.get("dias_credito", 0), limite_credito=data.get("limite_credito", 0),
            )
        except CRMError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        from apps.customers.serializers import ClienteSerializer

        return Response(ClienteSerializer(cliente).data, status=status.HTTP_201_CREATED)


class ContactoViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Contacto.objects.select_related("cliente", "prospecto")
    serializer_class = ContactoSerializer
    permission_classes = [permissions.IsAuthenticated]


class EtapaPipelineViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = EtapaPipeline.objects.select_related("empresa")
    serializer_class = EtapaPipelineSerializer
    permission_classes = [permissions.IsAuthenticated]


class OportunidadViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Oportunidad.objects.select_related("empresa", "cliente", "prospecto", "etapa_pipeline", "moneda", "responsable")
    serializer_class = OportunidadSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["estado", "etapa_pipeline", "responsable"]


class MoverEtapaOportunidadView(APIView):
    """POST /api/crm/oportunidades/<id>/mover-etapa/"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, oportunidad_id):
        serializer = MoverEtapaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        oportunidad = get_scoped_object(Oportunidad, request.user, oportunidad_id)
        etapa = get_scoped_object(
            EtapaPipeline, request.user, data["etapa_pipeline_id"], empresa=oportunidad.empresa
        )

        oportunidad = CRMService.mover_oportunidad_etapa(oportunidad, etapa, data.get("motivo_perdida", ""))
        return Response(OportunidadSerializer(oportunidad).data)


class PipelineResumenView(APIView):
    """GET /api/crm/pipeline/resumen/ -- cantidad y valor de oportunidades abiertas por etapa."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        empresa = request.user.empresa
        if not empresa and not request.user.is_superuser:
            return Response({"detail": "El usuario no tiene empresa asignada."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CRMService.pipeline_resumen(empresa))


class InteraccionViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Interaccion.objects.select_related("empresa", "cliente", "prospecto", "oportunidad", "usuario")
    serializer_class = InteraccionSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["tipo", "cliente", "prospecto", "completada"]

    def perform_create(self, serializer):
        serializer.save(usuario=self.request.user)

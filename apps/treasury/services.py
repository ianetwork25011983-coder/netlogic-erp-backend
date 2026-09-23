"""
Servicio de Tesorería (Módulo 11).

`registrar_cobro_factura` y `registrar_pago_proveedor` son los ÚNICOS
puntos que deben actualizar `DocumentoVenta.saldo_pendiente` /
`FacturaProveedor.saldo_pendiente`; el resto del ERP no debe tocar esos
campos directamente.

Todo saldo mutable (saldo pendiente de una factura, saldo de una cuenta
bancaria) se relee con `select_for_update()` DENTRO de la transacción
antes de validarlo y descontarlo. Leer el saldo de una instancia que ya
venía cargada en memoria permitía que dos cobros simultáneos de la misma
factura pasaran ambos la validación y la dejaran en negativo (lost
update clásico).
"""
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Sum

from .models import AperturaCaja, CierreCaja, Caja, CuentaBancaria, MovimientoBancario, MovimientoCaja


class TreasuryError(Exception):
    pass


class TreasuryService:
    @staticmethod
    @transaction.atomic
    def abrir_caja(caja, usuario, monto_inicial, moneda, observaciones=""):
        monto_inicial = Decimal(monto_inicial)
        if monto_inicial < 0:
            raise TreasuryError("El monto inicial de la caja no puede ser negativo.")
        if AperturaCaja.objects.filter(caja=caja, estado=AperturaCaja.ESTADO_ABIERTA).exists():
            raise TreasuryError(f"La caja {caja} ya tiene una apertura activa sin cerrar.")

        try:
            # `unique_apertura_activa_por_caja` es la red de seguridad real
            # si dos operadores abren la misma caja a la vez; la traducimos
            # a TreasuryError para que la vista responda 400 y no 500.
            with transaction.atomic():
                return AperturaCaja.objects.create(
                    caja=caja, usuario=usuario, monto_inicial=monto_inicial,
                    moneda=moneda, observaciones=observaciones,
                )
        except IntegrityError:
            raise TreasuryError(f"La caja {caja} ya tiene una apertura activa sin cerrar.") from None

    @staticmethod
    def _saldo_esperado_efectivo(apertura_caja):
        ingresos = apertura_caja.movimientos.filter(
            tipo=MovimientoCaja.TIPO_INGRESO, medio_pago=MovimientoCaja.MEDIO_EFECTIVO
        ).aggregate(total=Sum("monto"))["total"] or Decimal("0")
        egresos = apertura_caja.movimientos.filter(
            tipo=MovimientoCaja.TIPO_EGRESO, medio_pago=MovimientoCaja.MEDIO_EFECTIVO
        ).aggregate(total=Sum("monto"))["total"] or Decimal("0")
        return apertura_caja.monto_inicial + ingresos - egresos

    @classmethod
    @transaction.atomic
    def cerrar_caja(cls, apertura_caja, monto_contado_efectivo, usuario, observaciones=""):
        bloqueada = AperturaCaja.objects.select_for_update().get(pk=apertura_caja.pk)
        if bloqueada.estado != AperturaCaja.ESTADO_ABIERTA:
            raise TreasuryError("Esta apertura de caja ya está cerrada.")
        apertura_caja = bloqueada

        monto_esperado = cls._saldo_esperado_efectivo(apertura_caja)
        diferencia = Decimal(monto_contado_efectivo) - monto_esperado

        cierre = CierreCaja.objects.create(
            apertura_caja=apertura_caja, monto_contado_efectivo=monto_contado_efectivo,
            monto_esperado_efectivo=monto_esperado, diferencia=diferencia, usuario=usuario,
            observaciones=observaciones,
        )
        apertura_caja.estado = AperturaCaja.ESTADO_CERRADA
        apertura_caja.save(update_fields=["estado"])
        return cierre

    @staticmethod
    @transaction.atomic
    def registrar_movimiento(
        apertura_caja, *, tipo, concepto, medio_pago, monto, moneda, usuario,
        referencia_tipo="", referencia_id="", observaciones="",
    ):
        monto = Decimal(monto)
        if monto <= 0:
            raise TreasuryError("El monto del movimiento debe ser mayor a cero.")

        # El estado se relee bajo lock en lugar de confiar en la instancia
        # recibida: otra terminal pudo cerrar la sesión de caja entre que el
        # caller la cargó y este movimiento, y el arqueo ya cerrado no lo
        # incluiría.
        estado_actual = (
            AperturaCaja.objects.select_for_update().values_list("estado", flat=True).get(pk=apertura_caja.pk)
        )
        if estado_actual != AperturaCaja.ESTADO_ABIERTA:
            raise TreasuryError("No se pueden registrar movimientos en una caja cerrada.")

        return MovimientoCaja.objects.create(
            apertura_caja=apertura_caja, tipo=tipo, concepto=concepto, medio_pago=medio_pago,
            monto=monto, moneda=moneda, usuario=usuario, referencia_tipo=referencia_tipo,
            referencia_id=str(referencia_id) if referencia_id else "", observaciones=observaciones,
        )

    @classmethod
    @transaction.atomic
    def registrar_cobro_factura(cls, apertura_caja, documento_venta, monto, medio_pago, usuario, observaciones=""):
        from apps.billing.models import DocumentoVenta

        monto = Decimal(monto)
        if monto <= 0:
            raise TreasuryError("El monto a cobrar debe ser mayor a cero.")

        # Relectura bajo lock: sin esto, dos cajeros cobrando la misma
        # factura a la vez leen el mismo saldo, ambos pasan la validación
        # y la factura queda con saldo negativo (se cobra dos veces).
        documento_venta = DocumentoVenta.objects.select_for_update().get(pk=documento_venta.pk)

        if documento_venta.estado == DocumentoVenta.ESTADO_ANULADA:
            raise TreasuryError("No se puede cobrar una factura anulada.")
        if documento_venta.tipo_documento != DocumentoVenta.TIPO_FACTURA:
            raise TreasuryError(
                f"Solo se cobran facturas; este documento es {documento_venta.get_tipo_documento_display()}."
            )
        if documento_venta.saldo_pendiente <= 0:
            raise TreasuryError("La factura ya está totalmente cobrada.")
        if monto > documento_venta.saldo_pendiente:
            raise TreasuryError(
                f"El monto a cobrar ({monto}) supera el saldo pendiente de la factura ({documento_venta.saldo_pendiente})."
            )
        if documento_venta.moneda_id != apertura_caja.moneda_id:
            raise TreasuryError(
                f"La factura está en {documento_venta.moneda.code} y la caja opera en "
                f"{apertura_caja.moneda.code}: convierta el monto o use una caja en esa moneda."
            )

        movimiento = cls.registrar_movimiento(
            apertura_caja, tipo=MovimientoCaja.TIPO_INGRESO, concepto=MovimientoCaja.CONCEPTO_COBRO_FACTURA,
            medio_pago=medio_pago, monto=monto, moneda=documento_venta.moneda, usuario=usuario,
            referencia_tipo="DOCUMENTO_VENTA", referencia_id=documento_venta.id, observaciones=observaciones,
        )

        documento_venta.saldo_pendiente -= monto
        documento_venta.save(update_fields=["saldo_pendiente"])

        return movimiento

    @classmethod
    @transaction.atomic
    def registrar_pago_proveedor(cls, apertura_caja, factura_proveedor, monto, medio_pago, usuario, observaciones=""):
        from apps.purchases.models import FacturaProveedor

        monto = Decimal(monto)
        if monto <= 0:
            raise TreasuryError("El monto a pagar debe ser mayor a cero.")

        # Mismo lock que en el cobro: evita pagar dos veces la misma factura.
        factura_proveedor = FacturaProveedor.objects.select_for_update().get(pk=factura_proveedor.pk)

        if factura_proveedor.saldo_pendiente <= 0:
            raise TreasuryError("La factura del proveedor ya está totalmente pagada.")
        if monto > factura_proveedor.saldo_pendiente:
            raise TreasuryError(
                f"El monto a pagar ({monto}) supera el saldo pendiente de la factura ({factura_proveedor.saldo_pendiente})."
            )
        if factura_proveedor.moneda_id != apertura_caja.moneda_id:
            raise TreasuryError(
                f"La factura está en {factura_proveedor.moneda.code} y la caja opera en "
                f"{apertura_caja.moneda.code}: convierta el monto o use una caja en esa moneda."
            )

        movimiento = cls.registrar_movimiento(
            apertura_caja, tipo=MovimientoCaja.TIPO_EGRESO, concepto=MovimientoCaja.CONCEPTO_PAGO_PROVEEDOR,
            medio_pago=medio_pago, monto=monto, moneda=factura_proveedor.moneda, usuario=usuario,
            referencia_tipo="FACTURA_PROVEEDOR", referencia_id=factura_proveedor.id, observaciones=observaciones,
        )

        factura_proveedor.saldo_pendiente -= monto
        if factura_proveedor.saldo_pendiente <= 0:
            factura_proveedor.estado = FacturaProveedor.ESTADO_PAGADA
        else:
            factura_proveedor.estado = FacturaProveedor.ESTADO_PAGADA_PARCIAL
        factura_proveedor.save(update_fields=["saldo_pendiente", "estado"])

        return movimiento

    @staticmethod
    @transaction.atomic
    def registrar_movimiento_bancario(cuenta_bancaria, *, tipo, monto, usuario, referencia="", observaciones=""):
        monto = Decimal(monto)
        if monto <= 0:
            raise TreasuryError("El monto del movimiento bancario debe ser mayor a cero.")

        # El saldo se relee bajo lock: dos extracciones simultáneas sobre la
        # misma cuenta podían dejarla en descubierto pisándose el saldo.
        cuenta_bancaria = CuentaBancaria.objects.select_for_update().get(pk=cuenta_bancaria.pk)

        if tipo in (MovimientoBancario.TIPO_DEPOSITO, MovimientoBancario.TIPO_TRANSFERENCIA_ENTRADA):
            cuenta_bancaria.saldo_actual += monto
        else:
            if monto > cuenta_bancaria.saldo_actual:
                raise TreasuryError("La cuenta no tiene saldo suficiente para este movimiento.")
            cuenta_bancaria.saldo_actual -= monto
        cuenta_bancaria.save(update_fields=["saldo_actual"])

        return MovimientoBancario.objects.create(
            cuenta_bancaria=cuenta_bancaria, tipo=tipo, monto=monto, saldo_posterior=cuenta_bancaria.saldo_actual,
            referencia=referencia, observaciones=observaciones, usuario=usuario,
        )

"""
Genera un dataset sintetico grande para medir el comportamiento del ERP
con volumen real, y mide las consultas criticas con EXPLAIN ANALYZE.

No es un seed de demo: crea una empresa aparte ("Benchmark SA") con
catalogo y Kardex masivos, pensada para correr contra una base dedicada
(`erp_stock_bench`) y no contra los datos de trabajo.

    python manage.py seed_benchmark --productos 100000 --movimientos 500000
    python manage.py seed_benchmark --solo-medir

Escribe con `bulk_create` en lotes y salteando la capa de servicios a
proposito: el objetivo es llenar las tablas rapido para medir indices, no
ejercitar las reglas de negocio (para eso estan los tests).
"""
import random
import string
import time
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

LOTE = 5_000

MARCAS = [
    "Logitech", "HP", "Dell", "Lenovo", "Asus", "Acer", "Samsung", "LG", "Kingston",
    "Western Digital", "Seagate", "Intel", "AMD", "TP-Link", "Ubiquiti", "Mikrotik",
    "Epson", "Canon", "Brother", "APC", "Tripp Lite", "Corsair", "Gigabyte", "MSI",
]
TIPOS = [
    "Mouse", "Teclado", "Monitor", "Notebook", "Impresora", "Router", "Switch",
    "Access Point", "Disco SSD", "Disco HDD", "Memoria RAM", "Procesador",
    "Placa Madre", "Fuente", "Gabinete", "Cable HDMI", "Cable UTP", "UPS",
    "Webcam", "Auricular", "Parlante", "Hub USB", "Adaptador", "Cargador",
]
ATRIBUTOS = [
    "Inalambrico", "Bluetooth", "USB-C", "Gamer", "Pro", "Ultra", "Compacto",
    "Industrial", "24 pulgadas", "1TB", "512GB", "16GB", "8GB", "Gigabit",
    "Dual Band", "PoE", "Rackeable", "Portatil", "Recargable", "Premium",
]


class Command(BaseCommand):
    help = "Genera volumen sintetico y mide las consultas criticas con EXPLAIN ANALYZE."

    def add_arguments(self, parser):
        parser.add_argument("--productos", type=int, default=100_000)
        parser.add_argument("--movimientos", type=int, default=500_000)
        parser.add_argument("--clientes", type=int, default=20_000)
        parser.add_argument("--facturas", type=int, default=50_000)
        parser.add_argument(
            "--solo-medir", action="store_true",
            help="No genera datos; solo corre las mediciones sobre lo que ya existe.",
        )
        parser.add_argument(
            "--semilla", type=int, default=42,
            help="Semilla del generador aleatorio, para que las corridas sean comparables.",
        )

    def handle(self, *args, **opts):
        if connection.vendor != "postgresql":
            self.stderr.write(self.style.ERROR(
                f"Este comando mide indices de PostgreSQL; motor actual: {connection.vendor}."
            ))
            return

        random.seed(opts["semilla"])

        if not opts["solo_medir"]:
            contexto = self._crear_estructura()
            self._crear_productos(contexto, opts["productos"])
            self._crear_clientes(contexto, opts["clientes"])
            self._crear_movimientos(contexto, opts["movimientos"])
            self._crear_facturas(contexto, opts["facturas"])
            self._analizar()

        self._resumen_volumen()
        self._medir()

    # ------------------------------------------------------------------
    # Generacion
    # ------------------------------------------------------------------
    def _crear_estructura(self):
        from apps.accounts.models import User
        from apps.companies.models import Deposito, Empresa, PuntoVenta, Sucursal
        from apps.currencies.models import Currency
        from apps.products.models import Impuesto, UnidadMedida

        self.stdout.write("Creando estructura base...")

        pyg, _ = Currency.objects.get_or_create(
            code="PYG", defaults={"name": "Guarani", "symbol": "G", "decimal_places": 0, "is_base": True},
        )
        unidad, _ = UnidadMedida.objects.get_or_create(codigo="UN", defaults={"nombre": "Unidad"})
        iva10, _ = Impuesto.objects.get_or_create(nombre="IVA 10%", defaults={"tasa_porcentaje": Decimal("10")})

        empresa, _ = Empresa.objects.get_or_create(
            ruc="80099999-9",
            defaults={
                "razon_social": "Benchmark SA", "nombre_comercial": "Benchmark",
                "moneda_default": pyg, "direccion": "Sintetica 1000", "timbrado_numero": "99999999",
            },
        )
        sucursal, _ = Sucursal.objects.get_or_create(
            empresa=empresa, codigo="001",
            defaults={"nombre": "Casa Matriz", "es_casa_matriz": True},
        )
        deposito, _ = Deposito.objects.get_or_create(
            sucursal=sucursal, codigo="D01", defaults={"nombre": "Deposito Central"},
        )
        punto_venta, _ = PuntoVenta.objects.get_or_create(
            sucursal=sucursal, codigo="P01",
            defaults={"nombre": "Caja 1", "establecimiento": "001", "punto_expedicion": "001"},
        )
        user, creado = User.objects.get_or_create(
            email="bench@benchmark.test",
            defaults={"first_name": "Bench", "last_name": "Mark", "empresa": empresa},
        )
        if creado:
            user.set_password("Benchmark123!")
            user.save(update_fields=["password"])

        return {
            "empresa": empresa, "sucursal": sucursal, "deposito": deposito,
            "punto_venta": punto_venta, "user": user, "pyg": pyg,
            "unidad": unidad, "impuesto": iva10,
        }

    def _crear_productos(self, ctx, cantidad):
        from apps.products.models import Producto

        existentes = Producto.objects.filter(empresa=ctx["empresa"]).count()
        faltan = cantidad - existentes
        if faltan <= 0:
            self.stdout.write(f"  productos: ya hay {existentes}, no genero mas")
            return

        self.stdout.write(f"Generando {faltan:,} productos...")
        inicio = time.perf_counter()
        metodos = [Producto.METODO_PROMEDIO, Producto.METODO_FIFO, Producto.METODO_LIFO]

        buffer = []
        for i in range(existentes, existentes + faltan):
            nombre = f"{random.choice(TIPOS)} {random.choice(MARCAS)} {random.choice(ATRIBUTOS)}"
            buffer.append(Producto(
                empresa=ctx["empresa"], codigo=f"BM-{i:07d}",
                sku=f"SKU{i:08d}",
                codigo_barras="".join(random.choices(string.digits, k=13)),
                nombre=nombre,
                unidad_medida=ctx["unidad"], impuesto=ctx["impuesto"],
                moneda_costo=ctx["pyg"], moneda_precio=ctx["pyg"],
                costo=Decimal(random.randrange(5_000, 500_000)),
                precio=Decimal(random.randrange(10_000, 900_000)),
                metodo_costeo=random.choice(metodos),
                stock_minimo=Decimal("5"), stock_maximo=Decimal("200"),
                active=random.random() > 0.05,
            ))
            if len(buffer) >= LOTE:
                Producto.objects.bulk_create(buffer, batch_size=LOTE)
                buffer.clear()
        if buffer:
            Producto.objects.bulk_create(buffer, batch_size=LOTE)

        self.stdout.write(f"  productos listos en {time.perf_counter() - inicio:.1f}s")

    def _crear_clientes(self, ctx, cantidad):
        from apps.customers.models import Cliente

        existentes = Cliente.objects.filter(empresa=ctx["empresa"]).count()
        faltan = cantidad - existentes
        if faltan <= 0:
            self.stdout.write(f"  clientes: ya hay {existentes}, no genero mas")
            return

        self.stdout.write(f"Generando {faltan:,} clientes...")
        buffer = []
        for i in range(existentes, existentes + faltan):
            buffer.append(Cliente(
                empresa=ctx["empresa"],
                razon_social=f"Cliente Sintetico {i:06d} SA",
                ruc=f"800{i:06d}-{i % 10}",
                moneda_default=ctx["pyg"],
                limite_credito=Decimal(random.randrange(0, 50_000_000, 1_000_000)),
                dias_credito=random.choice([0, 15, 30, 45, 60]),
            ))
            if len(buffer) >= LOTE:
                Cliente.objects.bulk_create(buffer, batch_size=LOTE)
                buffer.clear()
        if buffer:
            Cliente.objects.bulk_create(buffer, batch_size=LOTE)

    def _crear_movimientos(self, ctx, cantidad):
        """
        Kardex sintetico. Escribe `MovimientoInventario` y `StockBalance`
        directo con bulk_create, salteando InventoryService: el objetivo es
        llenar la tabla para medir indices, no recalcular costeo fila por
        fila (eso tomaria horas y ya esta cubierto por los tests).
        """
        from apps.inventory.models import MovimientoInventario, StockBalance
        from apps.products.models import Producto

        existentes = MovimientoInventario.objects.filter(producto__empresa=ctx["empresa"]).count()
        faltan = cantidad - existentes
        if faltan <= 0:
            self.stdout.write(f"  movimientos: ya hay {existentes}, no genero mas")
            return

        self.stdout.write(f"Generando {faltan:,} movimientos de Kardex...")
        inicio = time.perf_counter()

        producto_ids = list(
            Producto.objects.filter(empresa=ctx["empresa"]).values_list("id", flat=True)
        )
        if not producto_ids:
            self.stderr.write("  no hay productos; genere productos primero")
            return

        # Saldos: una fila por producto, con cantidad y costo verosimiles.
        if not StockBalance.objects.filter(deposito=ctx["deposito"]).exists():
            self.stdout.write("  creando saldos...")
            StockBalance.objects.bulk_create(
                [
                    StockBalance(
                        producto_id=pid, deposito=ctx["deposito"], lote=None,
                        cantidad=Decimal(random.randrange(0, 500)),
                        costo_promedio_pyg=Decimal(random.randrange(5_000, 500_000)),
                    )
                    for pid in producto_ids
                ],
                batch_size=LOTE, ignore_conflicts=True,
            )

        ahora = timezone.now()
        tipos = [MovimientoInventario.TIPO_ENTRADA] * 3 + [MovimientoInventario.TIPO_SALIDA] * 7
        buffer = []
        for i in range(faltan):
            cant = Decimal(random.randrange(1, 50))
            costo = Decimal(random.randrange(5_000, 500_000))
            buffer.append(MovimientoInventario(
                producto_id=random.choice(producto_ids), deposito=ctx["deposito"], lote=None,
                tipo_movimiento=random.choice(tipos), cantidad=cant,
                costo_unitario_pyg=costo, costo_total_pyg=(costo * cant).quantize(Decimal("1")),
                saldo_cantidad_posterior=Decimal(random.randrange(0, 500)),
                saldo_valor_posterior_pyg=Decimal(random.randrange(0, 100_000_000)),
                documento_tipo=random.choice(["FACTURA", "RECEPCION_COMPRA", "AJUSTE_MANUAL"]),
                documento_referencia=f"001-001-{random.randrange(1, 999999):07d}",
                usuario=ctx["user"],
            ))
            if len(buffer) >= LOTE:
                MovimientoInventario.objects.bulk_create(buffer, batch_size=LOTE)
                buffer.clear()
                if (i + 1) % 100_000 == 0:
                    self.stdout.write(f"    {i + 1:,}/{faltan:,}")
        if buffer:
            MovimientoInventario.objects.bulk_create(buffer, batch_size=LOTE)

        # `fecha` es auto_now_add: todas quedan con el mismo instante, lo que
        # rompe la correlacion fisica que necesita BRIN. La repartimos sobre
        # tres anios respetando el orden de insercion (id creciente = fecha
        # creciente), que es como crece el Kardex en produccion.
        self.stdout.write("  repartiendo fechas sobre 3 anios (para que BRIN sea representativo)...")
        with connection.cursor() as c:
            c.execute(
                """
                UPDATE inventory_movimientoinventario m
                SET fecha = %s::timestamptz - (
                    (SELECT max(id) FROM inventory_movimientoinventario) - m.id
                ) * interval '3 minutes'
                """,
                [ahora],
            )

        self.stdout.write(f"  Kardex listo en {time.perf_counter() - inicio:.1f}s")

    def _crear_facturas(self, ctx, cantidad):
        from apps.billing.models import DocumentoVenta
        from apps.customers.models import Cliente

        existentes = DocumentoVenta.objects.filter(empresa=ctx["empresa"]).count()
        faltan = cantidad - existentes
        if faltan <= 0:
            self.stdout.write(f"  facturas: ya hay {existentes}, no genero mas")
            return

        self.stdout.write(f"Generando {faltan:,} facturas...")
        cliente_ids = list(Cliente.objects.filter(empresa=ctx["empresa"]).values_list("id", flat=True))
        hoy = timezone.now().date()

        buffer = []
        for i in range(existentes, existentes + faltan):
            total = Decimal(random.randrange(50_000, 20_000_000))
            # ~15% quedan con saldo pendiente: es la proporcion que hace
            # util el indice parcial de cuentas por cobrar.
            pendiente = total if random.random() < 0.15 else Decimal("0")
            dias = random.randrange(0, 1095)
            buffer.append(DocumentoVenta(
                empresa=ctx["empresa"], sucursal=ctx["sucursal"], punto_venta=ctx["punto_venta"],
                tipo_documento=DocumentoVenta.TIPO_FACTURA, numero=f"001-001-{i:07d}",
                cliente_id=random.choice(cliente_ids), moneda=ctx["pyg"], tipo_cambio_pyg=Decimal("1"),
                condicion_venta=random.choice([DocumentoVenta.CONDICION_CONTADO, DocumentoVenta.CONDICION_CREDITO]),
                estado=DocumentoVenta.ESTADO_EMITIDA,
                subtotal=total, impuesto_total=Decimal("0"), total=total, total_pyg=total,
                saldo_pendiente=pendiente,
                fecha_emision=hoy - timezone.timedelta(days=dias),
                fecha_vencimiento=hoy - timezone.timedelta(days=dias) + timezone.timedelta(days=30),
                usuario=ctx["user"],
            ))
            if len(buffer) >= LOTE:
                DocumentoVenta.objects.bulk_create(buffer, batch_size=LOTE)
                buffer.clear()
        if buffer:
            DocumentoVenta.objects.bulk_create(buffer, batch_size=LOTE)

    def _analizar(self):
        """Sin ANALYZE el planner usa estadisticas viejas y elige mal."""
        self.stdout.write("Corriendo ANALYZE...")
        with connection.cursor() as c:
            c.execute("ANALYZE")

    # ------------------------------------------------------------------
    # Medicion
    # ------------------------------------------------------------------
    def _resumen_volumen(self):
        self.stdout.write(self.style.MIGRATE_HEADING("\nVolumen actual"))
        with connection.cursor() as c:
            c.execute("""
                SELECT relname, n_live_tup, pg_size_pretty(pg_total_relation_size(relid))
                FROM pg_stat_user_tables WHERE n_live_tup > 1000
                ORDER BY n_live_tup DESC LIMIT 10
            """)
            for nombre, filas, tam in c.fetchall():
                self.stdout.write(f"  {nombre:<44}{filas:>12,}  {tam}")
            c.execute("SELECT pg_size_pretty(pg_database_size(current_database()))")
            self.stdout.write(f"  {'TOTAL':<44}{'':>12}  {c.fetchone()[0]}")

    def _medir(self):
        from apps.companies.models import Empresa

        empresa = Empresa.objects.filter(ruc="80099999-9").first()
        if empresa is None:
            self.stderr.write("No existe la empresa Benchmark SA; corra el comando sin --solo-medir.")
            return

        self.stdout.write(self.style.MIGRATE_HEADING("\nConsultas criticas (EXPLAIN ANALYZE)"))

        casos = [
            (
                "Busqueda del POS (ILIKE en 4 columnas)",
                """
                SELECT id, codigo, nombre FROM products_producto
                WHERE empresa_id = %s AND (
                    codigo ILIKE '%%teclado%%' OR nombre ILIKE '%%teclado%%'
                    OR sku ILIKE '%%teclado%%' OR codigo_barras ILIKE '%%teclado%%')
                LIMIT 25
                """,
                [empresa.id],
            ),
            (
                "Cuentas por cobrar (facturas con saldo)",
                """
                SELECT id, numero, saldo_pendiente FROM billing_documentoventa
                WHERE empresa_id = %s AND saldo_pendiente > 0
                ORDER BY fecha_vencimiento LIMIT 50
                """,
                [empresa.id],
            ),
            (
                "Kardex por rango de fecha (BRIN)",
                """
                SELECT count(*), sum(costo_total_pyg) FROM inventory_movimientoinventario
                WHERE fecha >= now() - interval '30 days'
                """,
                [],
            ),
            (
                "Trazabilidad documento -> Kardex",
                """
                SELECT id FROM inventory_movimientoinventario
                WHERE documento_tipo = 'FACTURA' AND documento_referencia = '001-001-0000042'
                """,
                [],
            ),
            (
                "Valorizacion de inventario (agregado)",
                """
                SELECT sum(sb.cantidad * sb.costo_promedio_pyg)
                FROM inventory_stockbalance sb
                JOIN products_producto p ON p.id = sb.producto_id
                WHERE p.empresa_id = %s AND sb.cantidad > 0
                """,
                [empresa.id],
            ),
        ]

        for titulo, sql, params in casos:
            with connection.cursor() as c:
                c.execute("EXPLAIN (ANALYZE, BUFFERS, TIMING) " + sql, params)
                plan = [fila[0] for fila in c.fetchall()]

            tiempo = next((l for l in plan if "Execution Time" in l), "").strip()
            metodo = self._metodo_de_acceso(plan)
            self.stdout.write(f"\n  {titulo}")
            self.stdout.write(f"    acceso : {metodo}")
            self.stdout.write(f"    {tiempo.lower() or 'sin dato de tiempo'}")

    @staticmethod
    def _metodo_de_acceso(plan):
        """Resume como accedio el planner: lo que importa es si hubo Seq Scan."""
        interesantes = []
        for linea in plan:
            limpia = linea.strip()
            for marcador in ("Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan",
                             "Bitmap Index Scan", "Parallel Seq Scan"):
                if limpia.startswith("->") and marcador in limpia or limpia.startswith(marcador):
                    fragmento = limpia.lstrip("-> ").split("  (")[0]
                    if fragmento not in interesantes:
                        interesantes.append(fragmento)
                    break
        return " | ".join(interesantes[:4]) or "n/d"

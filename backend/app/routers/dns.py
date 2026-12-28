"""FastAPI Router for Cloudflare DNS, 1.1.1.1 DoH & Zone Management."""

from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from ..dns import cloudflare_dns, VALID_RECORD_TYPES
from ..auth import require_admin
from ..cache import apply_edge_cache_headers

router = APIRouter(prefix="/api/dns", tags=["Cloudflare DNS & 1.1.1.1 DoH"])


# =============================================================================
# PYDANTIC SCHEMAS
# =============================================================================

class DNSQueryRequest(BaseModel):
    domain: str = Field(..., description="Target hostname to resolve (e.g., export.arxiv.org, google.com)")
    record_type: str = Field("A", description="DNS record type: A, AAAA, CNAME, TXT, MX, etc.")
    do_dnssec: bool = Field(True, description="Request DNSSEC validation (AD bit)")


class CreateDNSRecordRequest(BaseModel):
    name: str = Field(..., description="Hostname (e.g. api.amra.ai or sub.domain.com)")
    type: str = Field("A", description="DNS Record Type (A, AAAA, CNAME, TXT, MX)")
    content: str = Field(..., description="IP address or canonical hostname target")
    ttl: int = Field(1, description="TTL in seconds (1 = Automatic Cloudflare default)")
    proxied: bool = Field(True, description="Enable Cloudflare Anycast CDN & DDoS proxy (Orange Cloud)")
    comment: Optional[str] = Field(None, description="Optional admin note")


class ToggleProxyRequest(BaseModel):
    proxied: bool = Field(..., description="True to enable Cloudflare proxy (Orange Cloud), False for DNS-only (Gray Cloud)")


# =============================================================================
# ENDPOINTS
# =============================================================================

@router.get("/records")
async def list_dns_records(response: Response):
    """Returns Cloudflare Zone DNS records with proxy status and DNSSEC configuration."""
    zone_data = await cloudflare_dns.list_zone_records()
    apply_edge_cache_headers(response, ttl_seconds=5, is_hit=False)
    return zone_data


@router.post("/query")
async def query_dns_doh(req: DNSQueryRequest):
    """Executes a live DNS-over-HTTPS query using Cloudflare 1.1.1.1 Anycast network."""
    clean_type = req.record_type.strip().upper()
    if clean_type not in VALID_RECORD_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported DNS record type '{req.record_type}'. Valid types: {sorted(list(VALID_RECORD_TYPES))}",
        )

    clean_domain = req.domain.strip()
    if not clean_domain or len(clean_domain) > 255:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Domain must be between 1 and 255 characters.",
        )

    result = await cloudflare_dns.resolve_doh(
        name=clean_domain,
        record_type=clean_type,
        do_dnssec=req.do_dnssec,
    )
    return result


@router.post("/records", status_code=status.HTTP_201_CREATED)
async def create_dns_record(
    req: CreateDNSRecordRequest,
    admin_user: Dict[str, Any] = Depends(require_admin),
):
    """Creates a new DNS record in the Cloudflare Zone (Authenticated)."""
    clean_type = req.type.strip().upper()
    if clean_type not in VALID_RECORD_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid record type: {req.type}")

    try:
        new_record = await cloudflare_dns.create_zone_record(
            name=req.name,
            record_type=clean_type,
            content=req.content,
            ttl=req.ttl,
            proxied=req.proxied,
            comment=req.comment,
        )
        return {
            "status": "success",
            "message": f"DNS {clean_type} record for {req.name} successfully created.",
            "record": new_record,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to create DNS record: {str(exc)}")


@router.patch("/records/{record_id}/proxy")
async def toggle_record_proxy(
    record_id: str,
    req: ToggleProxyRequest,
    admin_user: Dict[str, Any] = Depends(require_admin),
):
    """Toggles Cloudflare orange cloud proxy status (Proxied vs DNS-only) on a record."""
    try:
        updated = await cloudflare_dns.toggle_proxy_status(record_id, req.proxied)
        return {
            "status": "success",
            "record_id": record_id,
            "proxied": req.proxied,
            "message": f"Record {record_id} proxy status updated to {'Proxied (Orange Cloud)' if req.proxied else 'DNS Only (Gray Cloud)'}.",
            "record": updated,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to update proxy status: {str(exc)}")


@router.delete("/records/{record_id}")
async def delete_dns_record(
    record_id: str,
    admin_user: Dict[str, Any] = Depends(require_admin),
):
    """Deletes a DNS record from the Cloudflare Zone (Authenticated)."""
    success = await cloudflare_dns.delete_zone_record(record_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"Record {record_id} not found.")
    return {
        "status": "success",
        "record_id": record_id,
        "message": f"DNS record {record_id} successfully deleted from Cloudflare Zone.",
    }


@router.get("/health")
async def check_dependencies_dns_health(response: Response):
    """Probes upstream ML research dependencies (arXiv, OpenAlex, HF, Kaggle) using Cloudflare 1.1.1.1."""
    health_data = await cloudflare_dns.check_dependency_health()
    apply_edge_cache_headers(response, ttl_seconds=10, is_hit=False)
    return health_data


@router.get("/benchmark")
async def run_doh_concurrency_benchmark(concurrency: int = Query(25, ge=5, le=100)):
    """Benchmarks Cloudflare 1.1.1.1 DoH speed and throughput under concurrent load."""
    result = await cloudflare_dns.run_doh_benchmark(concurrency=concurrency)
    return result

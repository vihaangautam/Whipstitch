"""Buying Committee Auto-Expansion and Executive Discovery Service."""
from typing import Any, Dict, List, Optional
import uuid

from app.core.logging import get_logger
from app.services.profiling.serper_service import SerperService

# structlog, not logging.getLogger: the calls below pass structured kwargs, which the stdlib
# logger rejects with a TypeError the moment INFO is enabled — i.e. in production, not in tests.
logger = get_logger(__name__)

ROLE_SEARCH_TEMPLATES = {
    "Budget Owner": ["Chief Financial Officer", "CFO", "VP Finance", "Head of Finance"],
    "Security Reviewer": ["Head of InfoSec", "Chief Information Security Officer", "CISO", "Director Information Security", "VP IT"],
    "Legal & Contracts": ["Procurement Counsel", "Director of Procurement", "General Counsel", "Head of Legal", "Contracts Manager"],
    "Internal Champion": ["VP RevOps", "Director Revenue Operations", "Head of Sales Ops", "VP Sales Operations"],
}

class CommitteeService:
    """Resolves missing buying committee personas from live search. Never invents a person."""

    async def auto_find_candidate(
        self,
        company_name: str,
        domain: Optional[str],
        role_tag: str,
    ) -> Optional[Dict[str, Any]]:
        """Returns a person a live search ties to this company and role, else None."""
        if not company_name.strip():
            return None
        logger.info("searching_committee_candidate", company=company_name, domain=domain, role=role_tag)

        roles = ROLE_SEARCH_TEMPLATES.get(role_tag, [role_tag])
        found = await SerperService().find_decision_maker(company_name, domain or "", roles, strict=True)
        if not found["full_name"]:
            return None
        return {
            "id": str(uuid.uuid4()),
            "name": found["full_name"],
            "title": found["exact_title"],
            "email": None,  # search can't verify an address, so none is guessed
            "role_tag": role_tag,
            "linkedin_url": found["linkedin_url"],
            "verification_source": "Google search (LinkedIn profile), unverified",
        }


committee_service = CommitteeService()

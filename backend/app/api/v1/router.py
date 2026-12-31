from fastapi import APIRouter

from app.api.v1 import (
    admin, ai, approvals, auth, brands, calendar, certificates, client_memory, health, invitations, media, posts, public_approval,
    public_contact, public_email, reports, social_accounts, start, templates, webhooks, workspaces,
)

api_v1_router = APIRouter()
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(start.router)
api_v1_router.include_router(workspaces.router)
api_v1_router.include_router(invitations.router)
api_v1_router.include_router(invitations.public_router)
api_v1_router.include_router(brands.router)
api_v1_router.include_router(reports.router)
api_v1_router.include_router(posts.router)
api_v1_router.include_router(approvals.router)
api_v1_router.include_router(client_memory.router)
api_v1_router.include_router(public_approval.router)
api_v1_router.include_router(certificates.router)
api_v1_router.include_router(certificates.public_router)
api_v1_router.include_router(public_email.router)
api_v1_router.include_router(public_contact.router)
api_v1_router.include_router(ai.router)
api_v1_router.include_router(calendar.router)
api_v1_router.include_router(social_accounts.router)
api_v1_router.include_router(media.router)
api_v1_router.include_router(templates.router)
api_v1_router.include_router(webhooks.router)
api_v1_router.include_router(admin.router)
